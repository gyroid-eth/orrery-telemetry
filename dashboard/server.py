#!/usr/bin/env python3
"""Agent Dashboard — tmux 上で動く Claude エージェント一覧 + ワンクリック飛び先。

データソース (すべて read-only):
  - tmux           : セッション / アクティブペインのタイトル(Claude のライブ作業表示) / アタッチ状況
  - ORRERY Mail    : storage.sqlite3 から task_description(受けた指示の要約) / model /
                     最終アクティブ時刻 / 最後に受信した指示メッセージ

エンドポイント:
  GET  /              -> index.html
  GET  /api/agents    -> JSON (エージェント一覧、UI が数秒ごとにポーリング)
  POST /api/jump      -> {session: NAME} 受信。対応端末で tmux attach/resume
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import hashlib
import hmac
import http.client
import importlib.util
import inspect
import io
import ipaddress
import json
import logging
import math
import os
from pathlib import Path
import pathlib
import re
import secrets
import signal
import shlex
import shutil
import socket
import sqlite3
import ssl
import asyncio
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unicodedata
from dataclasses import dataclass, field, replace as _dataclass_replace
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from socketserver import TCPServer
import urllib.parse
import urllib.request
from collections import Counter, defaultdict, deque, OrderedDict
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from urllib.parse import urlparse, parse_qs, urlencode

# Public dashboard compatibility generation (docs/tests read this source).
API_GENERATION = 85
import runpy as _runtime_runpy
_PROCESS_API = _runtime_runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "bin/lib/process_observation.py")
)
_TMUX_API = None
_TMUX_API_LOCK = threading.Lock()


def _runtime_tmux_api():
    global _TMUX_API
    if _TMUX_API is None:
        with _TMUX_API_LOCK:
            if _TMUX_API is None:
                _TMUX_API = _runtime_runpy.run_path(
                    str(Path(__file__).resolve().parents[1] / "bin/lib/runtime_tmux.py")
                )
    return _TMUX_API


_SCOPE_API = _runtime_runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "bin/lib/instance_scope.py")
)
_MAIL_READ_STATE = _runtime_runpy.run_path(
    str(Path(__file__).resolve().parents[1] / "bin/lib/mail_read_state.py")
)
_read_instance_scope = _SCOPE_API["read_scope"]

# `server.py` is both an executable script and an importable dashboard module
# in the tests.  Support both import roots without coupling callers to cwd.
try:
    from dashboard import decode_rate
    from dashboard.network_similarity import similarity
    from dashboard import chrome_readiness, codex_models, conversation_usage, mail_signals, provider_stalls, human_wait, harness_runtime, harness_helpers, harness_context, harness_activity, dsh_history, hermes_history, mobile_stickers, spawn_failure, terminal_state, turn_outcome, turn_stalls
    from dashboard.display_cache import (
        _DisplayBusy, _DisplayReuse, _TimedReuse, _VersionedDisplayCache, directory_identity, file_version,
    )
    from dashboard.local_model_makers import LOCAL_MAKER_ASSETS
    from dashboard import context_observation, context_rotation_evidence
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    import decode_rate
    from network_similarity import similarity
    import chrome_readiness
    import codex_models
    import mail_signals
    import provider_stalls
    import turn_stalls
    import human_wait
    import harness_runtime
    import harness_helpers
    import harness_context
    import context_observation
    import context_rotation_evidence
    import harness_activity
    import dsh_history
    import hermes_history
    import mobile_stickers
    import spawn_failure
    import terminal_state
    import turn_outcome
    import conversation_usage
    from display_cache import (
        _DisplayBusy, _DisplayReuse, _TimedReuse, _VersionedDisplayCache, directory_identity, file_version,
    )
    from local_model_makers import LOCAL_MAKER_ASSETS

try:
    from dashboard.providers.codex_app import CodexAppRuntimeProvider
    from dashboard.display_observation import SessionObservation
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    from providers.codex_app import CodexAppRuntimeProvider
    from display_observation import SessionObservation

try:
    from dashboard.transcript_events import _claude_line_events, _codex_line_events, _tail_events
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    from transcript_events import _claude_line_events, _codex_line_events, _tail_events

try:
    from dashboard.quotas import build_default_service as _build_quota_service
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    from quotas import build_default_service as _build_quota_service

# Account quota telemetry is core: it reads what the local Claude and Codex
# installs already report, so it belongs to the canonical server rather than
# to an optional provider payload.  Acquisition lives in dashboard/quotas/.
QUOTA_SERVICE = _build_quota_service(dsh_enabled=lambda: _dsh_enabled())

try:
    from dashboard import claude_models as claude_models_mod
    from dashboard.claude_models import (
        BUNDLED_ALIASES as _CLAUDE_BUNDLED_ALIASES, alias_models as _claude_alias_models,
        bind_child_cli_path as _bind_claude_child_cli_path, default_model as _claude_alias_default,
        is_model_id as _is_claude_model_id, resolve_catalog as _resolve_claude_catalog,
    )
except ModuleNotFoundError:  # direct script execution
    import claude_models as claude_models_mod
    from claude_models import (
        BUNDLED_ALIASES as _CLAUDE_BUNDLED_ALIASES, alias_models as _claude_alias_models,
        bind_child_cli_path as _bind_claude_child_cli_path, default_model as _claude_alias_default,
        is_model_id as _is_claude_model_id, resolve_catalog as _resolve_claude_catalog,
    )


try:
    from dashboard import agent_card, agent_process, legacy_http_admission, claude_history, agy_history, machine_resources
    from dashboard.graph_data import _listener_mail_db
except ModuleNotFoundError:  # direct script execution
    import agent_card
    import agent_process
    import legacy_http_admission
    import claude_history
    import agy_history
    import machine_resources
    from graph_data import _listener_mail_db


def _same_origin_request(handler) -> bool:
    origin = (handler.headers.get("Origin") or "").strip()
    fetch_site = (handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    matches = legacy_http_admission.origin_matches(origin, getattr(handler, "_legacy_origins", frozenset()))
    return (not origin or matches) and fetch_site in {
        "",
        "none",
        "same-origin",
    }


def _env_path(name: str, default: str = "") -> str:
    value = os.environ.get(name, default).strip()
    return os.path.expanduser(value) if value else ""


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _env_text(name: str, default: str = "") -> str:
    return (os.environ.get(name, default) or default).strip()


def _resolve_mail_db() -> str:
    configured = _env_path("AGENTSTACK_MAIL_DB")
    return configured or _listener_mail_db() or _env_path(
        "AGENTSTACK_MAIL_DB", "~/.agentstack/mail/storage.sqlite3"
    )


PORT = _env_int("AGENTSTACK_PORT", 8770)
BIND_HOST = _env_text("AGENTSTACK_BIND_HOST", "127.0.0.1")
HERE = os.path.dirname(os.path.abspath(__file__))
INDEX_HTML = os.path.join(HERE, "index.html")
THEME_ASSETS = {
    **{"/"+name:(os.path.join(HERE,name),"text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8") for name in ("mail_flow.js","mail_flow.css","local_model_makers.js","network_node.js","network_core.js","network_graph.css")},
    **{"/assets/"+name: (os.path.join(HERE,"assets",name), "image/svg+xml") for name in ("anthropic.svg","openai.svg","google.svg","dot.svg","muse.svg","orbit.svg","orbit-light.svg",*LOCAL_MAKER_ASSETS)},
    "/theme_core.js": (os.path.join(HERE, "theme_core.js"), "text/javascript; charset=utf-8"),
    "/theme_controller.js": (
        os.path.join(HERE, "theme_controller.js"),
        "text/javascript; charset=utf-8",
    ),
    "/theme_light.css": (os.path.join(HERE, "theme_light.css"), "text/css; charset=utf-8"),
    "/mail_markdown.css": (os.path.join(HERE, "mail_markdown.css"), "text/css; charset=utf-8"),
    "/conversation_markdown.js": (
        os.path.join(HERE, "mobile", "conversation_markdown.js"), "text/javascript; charset=utf-8",
    ),
    # The help map is served the same way: a fixed file next to the page.
    "/help_map.js": (os.path.join(HERE, "help_map.js"), "text/javascript; charset=utf-8"),
    "/help_map.css": (os.path.join(HERE, "help_map.css"), "text/css; charset=utf-8"),
    # The cockpit tour's cue inside this page (tour_cue.js).
    "/tour_cue.js": (os.path.join(HERE, "tour_cue.js"), "text/javascript; charset=utf-8"),
    "/tour_cue.css": (os.path.join(HERE, "tour_cue.css"), "text/css; charset=utf-8"),
}
DB_PATH = _resolve_mail_db()
MAIL_ENV_PATH = _env_path("AGENTSTACK_MAIL_ENV", "~/.agentstack/mail/.env")
MAIL_HTTP_BEARER_MODE = _env_text(
    "AGENTSTACK_MAIL_HTTP_BEARER_MODE", "auto"
).lower()
VAULT = _env_path("AGENTSTACK_VAULT", "")
PROJECT_KEY = _env_text("AGENTSTACK_PROJECT_KEY", "")
LABEL_PREFIX = _env_text("AGENTSTACK_LABEL_PREFIX", "org.agentstack")
TERMINAL_SETTING = _env_text("AGENTSTACK_TERMINAL", "auto").lower()
HOOKS_DIR = _env_path("AGENTSTACK_HOOKS_DIR", "~/.agentstack/hooks")
# The POSIX cutover replaces the descriptor with the legacy services stopped.
# Keep the selected scope for this process so removal cannot downgrade it.
_INSTANCE_SCOPE = (None if os.name == "nt" else
                   _read_instance_scope(os.environ.get("AGENTSTACK_HOME") or Path(HOOKS_DIR).parent))
RUNTIME_DIR = _env_path("AGENTSTACK_RUNTIME_DIR", "~/.agentstack/runtime")
PERSISTENT_PROFILES_DIR = _env_path(
    "AGENTSTACK_PERSISTENT_PROFILES_DIR", "~/.agentstack/profiles"
)
MAIL_HOME = _env_path("AGENTSTACK_MAIL_HOME", "~/.agentstack/mail")
SIGNALS_DIR = _env_path("AGENTSTACK_SIGNALS_DIR", os.path.join(MAIL_HOME, "signals"))
MAIL_WATCHER_LABEL = f"{LABEL_PREFIX}.mail-watcher"
NOTIFY_DAEMON_LABEL = f"{LABEL_PREFIX}.notify-daemon"
# Per-user default (matches watch_agent_mail_signals.sh): a shared /tmp path
# let a second account on the same Mac collide with the first one's lock.
MAIL_WATCHER_LOCK_DIR = _env_path(
    "AGENTSTACK_MAIL_WATCHER_LOCK_DIR",
    os.path.join(RUNTIME_DIR, "mail-watcher.lock"),
)
MAIL_WATCHER_PIDFILE = _env_path(
    "AGENTSTACK_MAIL_WATCHER_PIDFILE",
    os.path.join(MAIL_WATCHER_LOCK_DIR, "watcher.pid"),
)
MAIL_WATCHER_HEARTBEAT = _env_path(
    "AGENTSTACK_MAIL_WATCHER_HEARTBEAT",
    os.path.join(os.path.dirname(MAIL_WATCHER_PIDFILE), "heartbeat"),
)
PORT_64 = os.path.join(HERE, "portraits_64")
# High-resolution portraits are optional distribution assets.  Keep the legacy
# 64px set as a graceful fallback when a downstream install does not ship them.
PORT_HI = os.path.join(HERE, "portraits_hi")
PORTRAIT_OVERLAY_DIR = _env_path("AGENTSTACK_PORTRAITS_DIR", "")
CUSTOM_PORTRAITS_PATH = _env_path("AGENTSTACK_CUSTOM_PORTRAITS", "")
DASHBOARD_LANG = _env_text("AGENTSTACK_LANG", "").lower()
DASHBOARD_MURMUR = _env_text("AGENTSTACK_MURMUR", "").lower()

_DASHBOARD_CONFIG_MARKER = b"const AGENTSTACK_SERVER_DEFAULTS={language:null,murmur:null};"


def _render_dashboard_index(
    source: bytes,
    language: str = DASHBOARD_LANG,
    murmur: str = DASHBOARD_MURMUR,
) -> bytes:
    """Inject allow-listed display defaults without exposing the server env."""
    config = {
        "language": language if language in {"ja", "en"} else None,
        "murmur": "off" if murmur == "off" else None,
    }
    if _dsh_enabled():
        config["dshEnabled"] = True
    if _is_wsl():
        config["mobileServe"] = True
    replacement = (
        "const AGENTSTACK_SERVER_DEFAULTS="
        + json.dumps(config, ensure_ascii=True, separators=(",", ":"))
        + ";"
    ).encode()
    return source.replace(_DASHBOARD_CONFIG_MARKER, replacement, 1)


def _resolve_version() -> str:
    """Resolve a shipped version artifact before falling back to git metadata."""
    for version_file in (os.path.join(os.path.dirname(HERE), "VERSION"), os.path.join(HERE, "VERSION")):
        try:
            with open(version_file, encoding="utf-8") as f:
                version = f.read().strip()
            if version:
                return version
        except OSError:
            pass
    try:
        return subprocess.run(
            ["git", "-C", os.path.dirname(HERE), "describe", "--tags", "--always", "--dirty"],
            capture_output=True, text=True, timeout=3,
        ).stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _project_key() -> str:
    if _INSTANCE_SCOPE is not None:
        return _INSTANCE_SCOPE.canonical_project_key
    return PROJECT_KEY or VAULT


def _roster_scope() -> dict:
    if _INSTANCE_SCOPE is None:
        return {"scope_mode": "project"}
    # Opening the actual Dashboard DB verifies scope and persistent identity.
    with _db():
        return {"scope_mode": "instance", "mail_instance_id": _INSTANCE_SCOPE.mail_instance_id}


def _add_mail_observation(row: dict, agent_id: int | None, *, observed: bool) -> None:
    row.update(
        mail_instance_id=_INSTANCE_SCOPE.mail_instance_id,
        mail_agent_id=agent_id,
        observation={"state": "observed" if observed else "unknown",
                     "reason": None if observed else "unobserved" if agent_id is not None else "unregistered"},
    )

# --- Model-string normalization (read-time, non-destructive) ---------------
# Each session registers a free-form `model` string, so the same model shows
# up under many spellings (claude-opus-4-7 / opus-4.7 / claude-opus-4-7[1m]).
# Fold them to one display label. Structural parser (<family>-<version>) so
# future versions (opus-4.8 ...) work with no code change. Source of truth:
# ORRERY Mail and the dashboard share these accepted provider spellings.
_MN_FAMILIES = ("fable", "mythos", "opus", "sonnet", "haiku", "gpt", "gemini", "grok",
                "llama", "qwen", "mistral", "deepseek", "glm")
_MN_FAMILY_RE = re.compile(
    r"(?P<family>" + "|".join(
        r"(?<![a-z0-9])glm" if family == "glm" else family
        for family in _MN_FAMILIES
    ) + r")[-_. ]*"
    r"v?(?P<version>\d+(?:[.\-]\d+)?)"
    r"(?P<variant>[-_]?(?:codex|thinking|mini|nano|turbo|flash|pro|preview|exp))?"
)
# GPT suffixes are identifiers, including future names and compound variants.
_GPT_MODEL_RE = re.compile(
    r"\bgpt[-_. ]*v?(?P<version>\d+(?:[.\-]\d+)?)"
    r"(?P<variant>(?:-[a-z0-9_]+)*)\b", re.IGNORECASE,
)


def _display_gpt_model(raw: str | None) -> str:
    family = _MN_FAMILY_RE.search((raw or "").lower())
    if not family or family.group("family") != "gpt":
        return ""
    match = _GPT_MODEL_RE.search(raw or "")
    if not match:
        return ""
    version = match.group("version").replace("-", ".")
    variant = "-".join(word[:1].upper() + word[1:] for word in match.group("variant").split("-")[1:])
    return f"GPT-{version}" + (f"-{variant}" if variant else "")


_MN_VENDOR_RE = re.compile(r"^(?:claude|anthropic|openai|google)[-_. ]*")
_MN_CTX_RE = re.compile(r"[\[\(\-_ ]*\d+\s*m(?:[-_ ]?context)?[\]\)]*\s*$")
_MN_DISPLAY = {"fable": "Fable", "mythos": "Mythos", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku",
               "gpt": "GPT", "gemini": "Gemini", "grok": "Grok",
               "llama": "Llama", "qwen": "Qwen", "mistral": "Mistral",
               "deepseek": "DeepSeek", "glm": "GLM"}
_MN_ALIASES: dict[str, str] = {}  # add codename->canonical when one appears


def _normalize_model(raw: str | None) -> str:
    if not raw or not raw.strip():
        return ""
    original = raw.strip()
    s = _MN_ALIASES.get(original.lower(), original.lower())
    s = _MN_VENDOR_RE.sub("", s)
    s = _MN_CTX_RE.sub("", s).strip()
    m = _MN_FAMILY_RE.search(s)
    if not m:
        return original
    if m.group("family") == "gpt":
        gpt = _GPT_MODEL_RE.match(s, m.start())
        if gpt:
            return "gpt-" + gpt.group("version").replace("-", ".") + gpt.group("variant")
    variant = (m.group("variant") or "").lstrip("-_")
    canon = f"{m.group('family')}-{m.group('version').replace('-', '.')}"
    return f"{canon}-{variant}" if variant else canon


def _display_model(raw: str | None) -> str:
    gpt = _display_gpt_model(raw)
    if gpt:
        return gpt
    canon = _normalize_model(raw)
    if not canon:
        return ""
    m = _MN_FAMILY_RE.search(canon)
    if not m:
        return canon
    fam = _MN_DISPLAY.get(m.group("family"), m.group("family").title())
    variant = (m.group("variant") or "").lstrip("-_")
    label = f"{fam} {m.group('version')}"
    return f"{label} {variant}" if variant else label


# family → 提供元 (network view の provider logo 判定に使用)。
# 不明 family は空文字を返し、フロントで logo 非描画。
_MN_PROVIDER = {
    "fable": "anthropic", "mythos": "anthropic",
    "opus": "anthropic", "sonnet": "anthropic", "haiku": "anthropic",
    "gpt": "openai",
    "gemini": "google", "grok": "xai",
    "llama": "meta", "qwen": "alibaba",
    "mistral": "mistral", "deepseek": "deepseek", "glm": "zai",
}


def _dsh_enabled() -> bool:
    """通常の更新では変えない、installerの明示opt-inだけを参照する。"""
    try:
        with open(os.path.join(HERE, "dsh-provider.json"), encoding="utf-8") as file:
            state = json.load(file)
        return isinstance(state, dict) and state.get("enabled") is True
    except (OSError, ValueError):
        return False



def _provider_of(raw: str | None) -> str:
    """モデル文字列から提供元キーを返す（"anthropic" / "openai" / ...）。
    判定不能なら空文字。display 用ではなく分類用なので canon に揃えて family を抽出。"""
    canon = _normalize_model(raw)
    if not canon:
        return ""
    if canon.lower() in {"deepseek-flash", "deepseek-official/deepseek-flash"}:
        return "deepseek" if _dsh_enabled() else ""
    m = _MN_FAMILY_RE.search(canon)
    if not m:
        # A program name stored where a model should be ("claude-code",
        # "codex") still names the vendor; better a logo than a blank LED.
        low = canon.lower()
        if "claude" in low or "anthropic" in low:
            return "anthropic"
        if "codex" in low or "openai" in low:
            return "openai"
        return ""
    return _MN_PROVIDER.get(m.group("family"), "")


# 1M ベータ枠の表記ゆれ: claude-opus-4-7[1m] / opus-4.7 1m / "(1M context)"
_MN_1M_RE = re.compile(r"(?:^|[\[\(\-_ ])1\s*m(?:[-_ ]?context)?(?:[\]\) ]|$)",
                        re.IGNORECASE)


def _ctx_window(raw: str | None) -> str:
    """モデル文字列に *明示された* コンテキスト窓だけ返す（権威はペイン側
    の statusline。ここは登録名に [1m] 等が付く場合のみの補完）。
    family からの推測 200K はしない＝1M セッションを誤表示しないため。"""
    if not raw or not raw.strip():
        return ""
    if _MN_1M_RE.search(raw):
        return "1M"
    m = re.search(r"([\d.]+\s*[mk])\s*[-_ ]?context", raw, re.IGNORECASE)
    return re.sub(r"\s+", "", m.group(1)).upper() if m else ""


def _safe_portrait_name(name: str) -> bool:
    return bool(name) and "/" not in name and "\\" not in name and ".." not in name


def _png_index(directory: str) -> dict[str, str]:
    """Map lower-cased stem -> file path for every safe PNG in a directory.

    Registered names are matched case-insensitively: agents are registered as
    `ProOpus` or `SeminarBot` while operators drop `proopus.png` into the
    overlay, and an exact-case miss used to fall through to the initials SVG
    without any signal that a portrait existed.
    """
    if not directory:
        return {}
    try:
        entries = sorted(os.listdir(directory))
    except OSError:
        return {}
    index: dict[str, str] = {}
    for f in entries:
        if not f.endswith(".png"):
            continue
        stem = f[:-4]
        if not _safe_portrait_name(stem):
            continue
        index.setdefault(stem.lower(), os.path.join(directory, f))
    return index


def _png_names(directory: str) -> set[str]:
    return {os.path.basename(path)[:-4] for path in _png_index(directory).values()}


def _portrait_set() -> set[str]:
    return _png_names(PORT_64) | _png_names(PORT_HI) | _png_names(PORTRAIT_OVERLAY_DIR)


def _portrait_file(name: str, hi: bool) -> str:
    if not _safe_portrait_name(name):
        return ""
    key = name.lower()
    # The operator's custom map (registered name -> portrait stem) is applied
    # server-side too, so a client that only knows the agent's name — the
    # cockpit proxying this endpoint — resolves the same face as the dashboard.
    mapped = _custom_portrait_map().get(key)
    if isinstance(mapped, str) and _safe_portrait_name(mapped):
        key = mapped.lower()
    if PORTRAIT_OVERLAY_DIR:
        fp = _png_index(PORTRAIT_OVERLAY_DIR).get(key)
        if fp:
            return fp
    if hi:
        fp = _png_index(PORT_HI).get(key)
        if fp:
            return fp
    return _png_index(PORT_64).get(key, "")


def _portrait_fallback(name: str, hi: bool) -> bytes:
    """Return a dependency-free initials portrait for valid unknown names."""
    size = 256 if hi else 64
    initials = (name[:2] or "??").upper()
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" '
        f'height="{size}" viewBox="0 0 64 64">'
        '<rect width="64" height="64" fill="#0e1012"/>'
        '<text x="32" y="32" fill="#c4c0b2" font-family="Menlo,monospace" '
        f'font-size="26" text-anchor="middle" dominant-baseline="central">{initials}</text></svg>'
    ).encode()


def _custom_portrait_map() -> dict:
    """registered name (lower-cased) -> portrait stem.

    Every PNG in the private overlay is a mapping by itself: dropping
    `SeminarBot.png` there is the whole configuration for an agent registered
    as SeminarBot. The browser decides from this map whether to request a
    portrait at all, so without these entries an overlay face was served on
    request but never requested. The explicit JSON map wins on conflicts.
    """
    merged: dict = {
        key: os.path.basename(path)[:-4]
        for key, path in _png_index(PORTRAIT_OVERLAY_DIR).items()
    }
    if CUSTOM_PORTRAITS_PATH:
        try:
            with open(CUSTOM_PORTRAITS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            data = {}
        if isinstance(data, dict):
            merged.update({str(k).lower(): v for k, v in data.items() if isinstance(v, str)})
    return merged


PORTRAITS = _portrait_set()


def mobile_portrait_payload(name: str) -> tuple[int,bytes,str]:
    """Named PC resolver, then science suffix; no map/path is returned."""
    try:
        from dashboard.mobile_projection import NAME,png_image
    except ModuleNotFoundError:
        from mobile_projection import NAME,png_image
    if not isinstance(name,str) or not NAME.fullmatch(name):
        return 400,b'portrait unavailable','text/plain'
    candidates=[_portrait_file(name,False)]
    # The bundled scientific names give the same longest suffix ordering as
    # PC scientistOf. Custom resolution is always attempted before this path.
    for scientist in sorted(_png_names(PORT_64),key=lambda s:(-len(s),s)):
        if name.lower().endswith(scientist.lower()):
            candidates.append(_portrait_file(scientist,False));break
    for file in dict.fromkeys(candidates):
        if not file or os.path.islink(file):continue
        try:
            with open(file,'rb') as source:data=source.read(512*1024+1)
        except OSError:continue
        if png_image(data):return 200,data,'image/png'
    return 404,b'portrait unavailable','text/plain'

# tmux フォーマットのフィールド区切り。制御文字 US(0x1f) はペインタイトルに出ない。
SEP = "\x1f"
_CLAUDE_CONVERSATION_TOOLS_ENV = "AGENTSTACK_CLAUDE_CONVERSATION_TOOLS"
# tmux 3.4 (Ubuntu 24.04) は `-F` 出力の制御文字を可視化して 4 文字の "\037"
# にする。macOS の 3.6a や WSL2 の tmux は素の 0x1f を返す。どちらも同じ
# 区切りとして受けないと、Linux では list-sessions の全行が 1 フィールドに
# なり、生きている agent が全部 gone に見える (#26)。
_SEP_ESCAPED = "\\037"


def _split_tmux_fields(line: str, maxsplit: int = -1) -> list[str]:
    """Split one `-F` output row on SEP, whether tmux emitted it raw or escaped."""
    return line.replace(_SEP_ESCAPED, SEP).split(SEP, maxsplit)

def _is_activity_glyph(ch: str) -> bool:
    """Claude Code のスピナー/アクティビティ先頭グリフか判定。

    Braille スピナー(U+2800–U+28FF)・ダ​ーバ​ッツの星(U+2700–U+27BF)・
    中黒(·)・ブレット(•)・アスタリスク演算子(∗) を広めにカバーする。
    """
    if not ch:
        return False
    o = ord(ch)
    return (
        0x2800 <= o <= 0x28FF  # Braille spinner frames
        or 0x2700 <= o <= 0x27BF  # ✳ ✶ ✻ ✽ など dingbats
        or ch in "·•∗*✢◐◓◑◒"
    )


def _stable_live(live: str) -> str:
    """先頭の回転グリフを除き、状態変化の署名に使える live 文言を返す。"""
    text = live.lstrip()
    while text and _is_activity_glyph(text[0]):
        text = text[1:].lstrip()
    return text


_OBSERVED_LIMIT = 4096
_observed: dict[str, tuple[tuple[object, ...], float | None]] = {}
_observed_lock = threading.Lock()


def _observe_activity(
    name: str, signature: tuple[object, ...], now: float,
) -> float | None:
    """署名が前回から変わった時刻を返す。初回観測は活動として数えない。"""
    with _observed_lock:
        previous = _observed.get(name)
        if previous is None:
            _observed[name] = (signature, None)
            return None
        previous_signature, changed_at = previous
        if previous_signature != signature:
            changed_at = now
            _observed[name] = (signature, changed_at)
        return changed_at


def _prune_observed(current_names: set[str]) -> None:
    """消滅した行を落とし、観測キャッシュに明示的な上限を設ける。"""
    with _observed_lock:
        for name in set(_observed) - current_names:
            _observed.pop(name, None)
        overflow = len(_observed) - _OBSERVED_LIMIT
        if overflow > 0:
            oldest = sorted(
                _observed,
                key=lambda name: _observed[name][1] or 0,
            )[:overflow]
            for name in oldest:
                _observed.pop(name, None)

# 実エージェントではないインフラ/プールセッション
INFRA_NAMES = {"mail-watcher"}
WARMUP_NAMES = {"warm-opus", "warm-sonnet"}


# --------------------------------------------------------------------------- #
# tmux
# --------------------------------------------------------------------------- #

# One consumer per tmux endpoint, kept while that endpoint's socket is the same
# file. Building one resolves and verifies the endpoint (a display-message
# process each time); _tmux_run used to build one per tmux command, about a
# fifth of a /api/agents computation. What is reused is only the endpoint
# resolution. Every use, kept or new, first passes the same entry check as a
# build (_tmux_helper_entry: the installed helper, or the negative admission
# when it is missing), and the key is the exact socket path the shared resolver
# picks now (runtime_tmux.legacy_endpoint), so an alias that now points
# elsewhere is a new endpoint. Every command is still admitted
# by the consumer. A restarted server makes a new socket file: rebuilt.
_TMUX_CONSUMER_LOCK = threading.Lock()
_TMUX_CONSUMER_CACHE: dict = {"key": None, "consumer": None, "entry": None}


def _reset_tmux_consumer_cache():
    with _TMUX_CONSUMER_LOCK:
        _TMUX_CONSUMER_CACHE.update(key=None, consumer=None, entry=None)


def _tmux_helper_entry():
    """The installed transport helper a consumer is built from. Run before every
    use, kept consumer or not."""
    path=Path(HOOKS_DIR).parent/'bin/lib/runtime_tmux.py'
    if not path.is_file():
        return None
    return path, path.with_name('legacy_consumer.py').is_file()


def _consumer_still_current(consumer) -> bool:
    transport = getattr(consumer, 'transport', None)
    tmux = getattr(consumer, 'tmux', None)
    identity = getattr(transport, 'identity', None)
    if identity is None or not isinstance(tmux, dict) or 'validate_socket' not in tmux:
        return False
    try:
        return tmux['validate_socket'](transport.path) == identity
    except Exception:
        return False


def _tmux_consumer_key():
    """The endpoint the shared resolver picks now (its own legacy_endpoint, no
    process): a retargeted TMUX_TMPDIR alias or another TMUX is another key.
    None when it cannot be told this way; then nothing is kept."""
    try:
        api = _runtime_tmux_api()
        endpoint = api.get('legacy_endpoint') if isinstance(api, dict) else None
        if endpoint is None:
            return None
        path, server_pid = endpoint(environ=os.environ)
    except Exception:
        return None
    return (HOOKS_DIR, os.environ.get('AGENTSTACK_HOME'), str(path), server_pid, id(_runtime_tmux_api))


def _consumer_matches_key(consumer, key) -> bool:
    """The consumer's actual socket is exactly the endpoint the key names (the
    path the shared resolver picks now). The key and the build resolve at
    different moments, so an alias moved in between must not leave a consumer
    of one endpoint under the key of another."""
    transport = getattr(consumer, 'transport', None)
    path = getattr(transport, 'path', None)
    return path is not None and str(Path(path)) == key[2]


def _legacy_tmux_consumer():
    try:
        entry = _tmux_helper_entry()  # the same check a build makes, every time
    except RuntimeError:
        _reset_tmux_consumer_cache()  # refused: nothing kept carries past a refusal
        raise
    if entry is None:
        _reset_tmux_consumer_cache()
        return None
    key = _tmux_consumer_key()
    with _TMUX_CONSUMER_LOCK:
        if key is not None and _TMUX_CONSUMER_CACHE["key"] == key and _TMUX_CONSUMER_CACHE["entry"] == entry:
            consumer = _TMUX_CONSUMER_CACHE["consumer"]
            if (consumer is not None and _consumer_matches_key(consumer, key)
                    and _consumer_still_current(consumer)):
                return consumer
    consumer = _build_legacy_tmux_consumer(entry)
    with _TMUX_CONSUMER_LOCK:
        if (key is not None and consumer is not None and _consumer_matches_key(consumer, key)
                and _consumer_still_current(consumer)):
            _TMUX_CONSUMER_CACHE.update(key=key, consumer=consumer, entry=entry)
        else:
            _TMUX_CONSUMER_CACHE.update(key=None, consumer=None, entry=None)
    return consumer


def _build_legacy_tmux_consumer(entry=None):
    entry = _tmux_helper_entry() if entry is None else entry
    if entry is None:
        return None
    path, has_factory = entry
    api = _runtime_tmux_api()
    home=Path(os.environ.get('AGENTSTACK_HOME',str(Path(HOOKS_DIR).parent)))
    if 'LegacyConsumer' in api:return api['LegacyConsumer'](home)
    factory=path.with_name('legacy_consumer.py')
    if has_factory:
        return _runtime_runpy.run_path(str(factory))['LegacyConsumer'](home,transport_api=api)
    raise RuntimeError('GLOBAL_TARGET_HELPER_UNAVAILABLE')

def _tmux_run(args,**kwargs):
    if args and args[0] == 'new-session':
        env = kwargs.get('env')
        kwargs['env'] = dict(os.environ if env is None else env)
        kwargs['env'].pop('NO_COLOR', None)
    consumer=_legacy_tmux_consumer()
    if consumer is None:return subprocess.run(['tmux',*args],**kwargs)
    return consumer.command(args,**kwargs)

def _tmux_stdout(args: list[str]) -> str | None:
    try:
        out = _tmux_run(
            args,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return out.stdout if out.returncode == 0 else None
    except Exception:
        return None


def _tmux(args: list[str]) -> str:
    return _tmux_stdout(args) or ""


_DISPLAY_SESSION_OBSERVATION = SessionObservation()
_DISPLAY_OBSERVATION_CONTEXT = threading.local()
_TMUX_ACTIVE_PANE_WITNESS = "#{session_id}/#{pane_id}/#{pane_pid}/#{pid}"
_TMUX_CLIENT_SESSION_WITNESS = "#{session_id}/#{pid}"


@contextlib.contextmanager
def _display_observation_scope():
    previous = getattr(_DISPLAY_OBSERVATION_CONTEXT, "active", False)
    _DISPLAY_OBSERVATION_CONTEXT.active = True
    try:
        yield
    finally:
        _DISPLAY_OBSERVATION_CONTEXT.active = previous


@contextlib.contextmanager
def _fresh_roster_observation_scope():
    previous = _fresh_roster_observation()
    _DISPLAY_OBSERVATION_CONTEXT.fresh_roster = True
    try:
        yield
    finally:
        _DISPLAY_OBSERVATION_CONTEXT.fresh_roster = previous


def _fresh_roster_observation():
    return getattr(_DISPLAY_OBSERVATION_CONTEXT, "fresh_roster", False)


def _display_tmux_identity():
    """Resolve the endpoint through the same admission as the tmux commands."""
    try:
        key = _tmux_consumer_key()
        if key is None:
            return None
        consumer = _legacy_tmux_consumer()
        if (consumer is None or not _consumer_matches_key(consumer, key)
                or not _consumer_still_current(consumer)
                or key != _tmux_consumer_key()):
            return None
        return key, consumer.transport.identity, consumer.transport.server_pid
    except Exception:
        return None


def _observe_display_tmux() -> tuple[dict, bool]:
    complete = True

    def read_inventory(*formats):
        nonlocal complete
        try:
            batch = getattr(_legacy_tmux_consumer(), "dashboard_inventory", None)
            if batch is None:
                return None
            output = batch(*formats)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            return None
        complete &= all(value is not None for value in output.values())
        return output

    def read(args: list[str]) -> str:
        nonlocal complete
        output = _tmux_stdout(args)
        if output is None:
            complete = False
            return ""
        return output

    # The socket can stay the same while a session or its active pane changes.
    # Retry a mismatch once with individual reads. Command failures retain
    # the existing partial-read behavior and never enter the shared cache.
    rows, consistent = _read_tmux_state(
        read, verify_generation=True, read_inventory=read_inventory,
    )
    if complete and not consistent:
        rows, consistent = _read_tmux_state(read, verify_generation=True)
    _prune_runtime_cache(rows)
    # A partial inventory must not re-enable notifications for a failed pane.
    if complete and consistent and _failed_codex_launches:
        with _rt_lock:
            for name, marker in list(_failed_codex_launches.items()):
                if rows.get(name, {}).get("codex_launch_id") != marker:
                    _failed_codex_launches.pop(name, None)
    return rows, complete and consistent


def _display_tmux_state() -> dict:
    if not getattr(_DISPLAY_OBSERVATION_CONTEXT, "active", False):
        return tmux_state()
    return _DISPLAY_SESSION_OBSERVATION.read(
        _observe_display_tmux, identity=_display_tmux_identity, fallback=tmux_state,
        allow_reuse=not _fresh_roster_observation(),
    )


def tmux_state() -> dict:
    """Batch session and active-pane metadata for the roster and its callers."""
    sessions, _ = _read_tmux_state(_tmux)
    _prune_runtime_cache(sessions)
    return sessions


def _read_tmux_state(
    read: Callable[[list[str]], str], *, verify_generation: bool = False,
    read_inventory: Callable[..., dict[str, str | None] | None] | None = None,
) -> tuple[dict, bool]:
    sessions: dict[str, dict] = {}
    expected_panes: dict[str, str] = {}
    matched_panes: set[str] = set()
    consistent = True

    session_fields = [
        "#{session_name}",
        "#{session_created}",
        "#{session_activity}",
        "#{session_id}",
        "#{AGENTSTACK_MAIL_DISABLED}",
        "#{AGENTSTACK_MAIL_DISABLED_REASON}",
        "#{PARENT_AGENT}",
        "#{AGENTSTACK_CODEX_LAUNCH_ID}",
        "#{pid}",
        "#{" + claude_history.CONVERSATION_RESUME_OPTION + "}",
        "#{" + _CLAUDE_CONVERSATION_TOOLS_ENV + "}",
    ]
    pane_fields = [
        "#{session_name}",
        "#{window_active}#{pane_active}",
        "#{pane_current_command}",
        "#{pane_pid}",
        "cwd=#{pane_current_path}",
        "#{pane_title}",
    ]
    client_fields = ["#{client_session}", "#{client_tty}"]
    if verify_generation:
        session_fields.append(_TMUX_ACTIVE_PANE_WITNESS)
        pane_fields.insert(0, _TMUX_ACTIVE_PANE_WITNESS)
        client_fields.append(_TMUX_CLIENT_SESSION_WITNESS)
    session_format, pane_format, client_format = map(SEP.join, (session_fields, pane_fields, client_fields))
    inventory = read_inventory(session_format, pane_format, client_format) if read_inventory else None

    def lines(*args: str) -> list[str]:
        output = read(list(args)) if inventory is None else inventory[args[0]]
        return (output or "").splitlines()

    for line in lines("list-sessions", "-F", session_format):
        parts = _split_tmux_fields(line)
        if verify_generation:
            if len(parts) != len(session_fields) or not re.fullmatch(r"\$\d+/%\d+/\d+/\d+", parts[-1]):
                consistent = False
                continue
            expected_panes[parts[0]] = parts[-1]
        if len(parts) < 3:
            continue
        name, created, activity = parts[0], parts[1], parts[2]
        sessions[name] = {
            "name": name,
            "created": _to_int(created),
            "session_id": parts[3] if len(parts) >= 4 else "",
            "mail_disabled": parts[4] if len(parts) >= 5 else "",
            "mail_disabled_reason": parts[5] if len(parts) >= 6 else "",
            "parent_agent": parts[6] if len(parts) >= 7 else "",
            "codex_launch_id": parts[7] if len(parts) >= 8 else "",
            "server_pid": parts[8] if len(parts) >= 9 else "",
            "tmux_pid": _to_int(parts[8]) if len(parts) >= 9 else 0,
            "claude_conversation_receipt": parts[9] if len(parts) >= 10 else "",
            "claude_conversation_tools": parts[10] if len(parts) >= 11 else "",
            "activity": _to_int(activity),
            "attached": False,
            "client_tty": None,
            "cmd": "",
            "pane_pid": 0,
            "cwd": None,
            "title": "",
        }

    # アクティブウィンドウのアクティブペインだけを採用 (title last + maxsplit)
    for line in lines("list-panes", "-a", "-F", pane_format):
        parts = _split_tmux_fields(line, len(pane_fields) - 1)
        if verify_generation:
            if len(parts) != len(pane_fields):
                consistent = False
                continue
            witness, *parts = parts
        cwd = None
        if len(parts) >= 5:
            name, flags, cmd, pane_pid = parts[:4]
            if len(parts) == 6 and parts[4].startswith("cwd="):
                cwd = agent_card.absolute_cwd(parts[4][4:])
                title = parts[5]
            else:
                title = SEP.join(parts[4:])
        elif len(parts) == 4:
            # demo / older fake tmux adapters may still emit the historical
            # four-field row even when a fifth format field was requested.
            name, flags, cmd, title = parts
            pane_pid = ""
        else:
            continue
        if flags != "11":  # active window + active pane
            continue
        if verify_generation:
            if expected_panes.get(name) != witness or name in matched_panes:
                consistent = False
                continue
            matched_panes.add(name)
        if name in sessions:
            sessions[name]["cmd"] = cmd
            sessions[name]["pane_pid"] = _to_int(pane_pid)
            sessions[name]["cwd"] = cwd
            sessions[name]["title"] = title

    for line in lines("list-clients", "-F", client_format):
        parts = _split_tmux_fields(line)
        if verify_generation:
            row = sessions.get(parts[0])
            if len(parts) != len(client_fields) or row is None or parts[-1] != f"{row['session_id']}/{row['server_pid']}":
                consistent = False
                continue
        if len(parts) < 2:
            continue
        sname, tty = parts[0], parts[1]
        if sname in sessions:
            sessions[sname]["attached"] = True
            sessions[sname]["client_tty"] = tty

    return sessions, consistent and expected_panes.keys() == matched_panes


def _to_int(s: str) -> int:
    try:
        return int(s)
    except (ValueError, TypeError):
        return 0


_PROCESS_TREE_TTL = 4.5
_PROCESS_TREE_CACHE: dict[str, object] = {"ts": 0.0, "tree": None}
_PROCESS_TREE_LOCK = threading.Lock()


def _parse_process_tree(
    output: str,
) -> tuple[dict[int, str], dict[int, list[int]]] | None:
    """Parse one `ps -axo pid,ppid,comm` snapshot."""
    names: dict[int, str] = {}
    children: dict[int, list[int]] = {}
    for line in output.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) != 3:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
        except ValueError:
            continue
        names[pid] = os.path.basename(parts[2]).lower()
        children.setdefault(ppid, []).append(pid)
    return (names, children) if names else None


def _read_process_tree():
    if sys.platform != "win32":
        try:
            result = subprocess.run(
                ["ps", "-axo", "pid=,ppid=,comm="],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if result.returncode == 0:
                return _parse_process_tree(result.stdout)
        except (OSError, subprocess.SubprocessError):
            pass
    return None


def _process_tree_snapshot(*, fresh: bool = False) -> tuple[dict[int, str], dict[int, list[int]]] | None:
    """Return one cached host process tree, or None when it cannot be measured.

    Dashboard polling happens every five seconds. Keep this on the same 4.5s
    cadence as pane runtime reads so Deck / Network / EXIT share one `ps`
    snapshot instead of spawning `ps` once per session or per consumer.
    """
    with _PROCESS_TREE_LOCK:
        now = time.monotonic()
        cached_at = float(_PROCESS_TREE_CACHE.get("ts") or 0.0)
        if not fresh and not _fresh_roster_observation() and cached_at and now - cached_at < _PROCESS_TREE_TTL:
            return _PROCESS_TREE_CACHE.get("tree")  # type: ignore[return-value]

        tree = _read_process_tree()
        _PROCESS_TREE_CACHE.update(ts=now, tree=tree)
        return tree


def _is_codex_process_name(name: str) -> bool:
    executable = os.path.basename(name or "").lower()
    return executable == "codex" or executable.startswith("codex-")


def _is_claude_process_name(name: str) -> bool:
    # Native Claude Code installs run as `claude`, or as a binary named by its
    # version ("2.1.263") on 2.1.26x; the npm install runs under `node`.
    executable = os.path.basename(name or "").lower()
    return (
        executable == "claude"
        or executable == "node"
        or bool(_VERSION_CMD_RE.match(executable))
    )


def _is_antigravity_process_name(name: str) -> bool:
    executable = os.path.basename(name or "").lower()
    return executable == "agy"


def _supports_agent_process_liveness(program: str | None) -> bool:
    return program in harness_runtime.HARNESSES or (program or "").startswith(("codex", "claude", "antigravity"))


_NATIVE_COMMAND_CACHE = {}


def _native_harness_pid(root, process_tree, program):
    names, children = process_tree
    stack, seen, unknown = [root], set(), False
    now = time.monotonic()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        stack.extend(children.get(pid, ()))
        if not harness_runtime.possible_process(program, names.get(pid, '')):
            continue
        cached = _NATIVE_COMMAND_CACHE.get(pid)
        if not cached or now - cached[0] >= _PROCESS_TREE_TTL:
            command = None
            try:
                result = subprocess.run(['ps', '-p', str(pid), '-o', 'args='],
                                        capture_output=True, text=True, timeout=3)
                if result.returncode == 0:
                    command = result.stdout.strip()
            except (OSError, subprocess.SubprocessError):
                pass
            if len(_NATIVE_COMMAND_CACHE) > 512:
                _NATIVE_COMMAND_CACHE.clear()
            cached = _NATIVE_COMMAND_CACHE[pid] = (now, command)
        if cached[1] is None:
            unknown = True
        elif harness_runtime.matches_command(program, cached[1]):
            return pid, False
    return None, unknown


def _is_agent_process_name(name: str, program: str | None) -> bool:
    """Is this process the agent that `program` registered as?

    Codex, Claude, and Antigravity can all sit behind a shell wrapper, so the
    pane leader's name says nothing about whether the agent is alive. One
    provider-aware process-tree matcher is the source of truth for DECK,
    NETWORK, and provider-specific EXIT revalidation.
    """
    if (program or "").startswith("codex"):
        return _is_codex_process_name(name)
    if (program or "").startswith("claude"):
        return _is_claude_process_name(name)
    if (program or "").startswith("antigravity"):
        return _is_antigravity_process_name(name)
    return False


def _agent_process_pid(
    pane_pid: object,
    process_tree: tuple[dict[int, str], dict[int, list[int]]] | None,
    program: str | None,
    *,
    match=None,
) -> int | None:
    """Return the matching provider PID under a pane, or None when absent/unknown."""
    if not _supports_agent_process_liveness(program):
        return None
    try:
        root = int(pane_pid or 0)
    except (TypeError, ValueError):
        return None
    if root <= 0 or process_tree is None:
        return None
    names, children = process_tree
    if root not in names:
        return None
    if program in harness_runtime.HARNESSES:
        return _native_harness_pid(root, process_tree, program)[0]

    stack = [root]
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        name = names.get(pid, "")
        if _is_agent_process_name(name, program) and (match is None or match(pid, name, program)):
            return pid
        stack.extend(children.get(pid, ()))
    return None


def _action_process_births(pids, *, require_running=False, display=False):
    if not pids:
        return {}
    columns = "pid=,stat=,lstart=" if require_running else "pid=,lstart="
    if display and sys.platform == "darwin" and len(pids) > 1:
        # Darwin ps pays more for a multi-PID selector than for these
        # inexpensive columns across the process table.
        args = ["-axo", columns]
    else:
        args = ["-p", ",".join(map(str, sorted(pids))), "-o", columns]
    try:
        out = subprocess.run(["ps", *args],
                             env={**os.environ, "LC_ALL": "C"}, capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError):
        return {}
    births = {}
    for line in out.stdout.splitlines():
        parts = line.split(maxsplit=2 if require_running else 1)
        if require_running and (len(parts) != 3 or parts[1].startswith(("T", "t", "Z", "X"))):
            continue
        if len(parts) >= 2 and parts[0].isascii() and parts[0].isdigit():
            pid = int(parts[0])
            if pid in pids:
                births[pid] = parts[-1].strip()
    return births


def _action_launch_fields(session, program, tree):
    """Bind the tmux incarnation and the provider under its active pane."""
    sid, server = session.get("session_id", ""), session.get("server_pid", "")
    pane = session.get("pane_pid")
    if (not re.fullmatch(r"\$\d+", sid) or not str(server).isdigit()
            or not session.get("created") or not tree or pane not in tree[0]):
        return None
    provider = _agent_process_pid(pane, tree, program) or pane
    return (sid, str(server), session["created"], pane, provider, session.get("codex_launch_id", ""))


def _action_launch_revision(fields, births):
    if fields is None or any(pid not in births for pid in fields[3:5]):
        return None
    return hashlib.sha256(json.dumps([fields, *(births[pid] for pid in fields[3:5])]).encode()).hexdigest()


def _expected_action_launch(session, expected, program, *, allow_stopped=False, sessions=None):
    if not isinstance(expected, str) or not (
        re.fullmatch(r"[0-9a-f]{64}", expected) or allow_stopped and expected == "stopped"
    ):
        return False
    current = (tmux_state() if sessions is None else sessions).get(session)
    if expected == "stopped":
        return current is None
    if current is None:
        return False
    fields = _action_launch_fields(current, program, _process_tree_snapshot(fresh=True))
    return fields is not None and _action_launch_revision(fields, _action_process_births(set(fields[3:5]))) == expected


def _agent_process_alive(
    pane_pid: object,
    process_tree: tuple[dict[int, str], dict[int, list[int]]] | None,
    program: str | None,
) -> bool | None:
    """Return True/False when measured, None when liveness is unknowable."""
    if not _supports_agent_process_liveness(program):
        return None
    try:
        root = int(pane_pid or 0)
    except (TypeError, ValueError):
        return None
    if root <= 0 or process_tree is None:
        return None
    names, _children = process_tree
    if root not in names:
        return None
    if program in harness_runtime.HARNESSES:
        pid, unknown = _native_harness_pid(root, process_tree, program)
        return None if unknown else pid is not None
    return _agent_process_pid(root, process_tree, program) is not None


def _rotation_active_panes(names):
    fmt = SEP.join(("#{session_name}", "#{window_active}#{pane_active}", "#{pane_dead}",
                    "#{session_id}", "#{pid}", "#{session_created}", "#{pane_id}", "#{pane_pid}",
                    "#{AGENTSTACK_CODEX_LAUNCH_ID}"))
    output = _tmux_stdout(["list-panes", "-a", "-F", fmt])
    if not output:
        return {}
    sessions = {}
    seen = set()
    for line in output.splitlines():
        parts = _split_tmux_fields(line)
        if len(parts) != 9:
            return {}
        name, active, dead, sid, server, created, pane_id, pane_pid, marker = parts
        if active != "11" or name not in names:
            continue
        if name in seen:
            return {}
        seen.add(name)
        if dead == "0" and re.fullmatch(r"%[0-9]+", pane_id):
            sessions[name] = dict(session_id=sid, server_pid=server, created=_to_int(created),
                                  pane_id=pane_id, pane_pid=_to_int(pane_pid), codex_launch_id=marker)
    return sessions


def _rotation_launch_revisions(rows):
    """Return process revisions and the active panes they were measured from."""
    names = {row["name"]: row.get("program") for row in rows}
    sessions = _rotation_active_panes(names)
    if not sessions:
        return {}
    tree = _read_process_tree()
    launches = {}
    for name, session in sessions.items():
        program = names[name]
        if _agent_process_alive(session["pane_pid"], tree, program) is True:
            fields = _action_launch_fields(session, program, tree)
            if fields is not None:
                launches[name] = fields
    births = _action_process_births({pid for fields in launches.values() for pid in fields[3:5]}, require_running=True)
    if not births:
        return {}
    # The old process can stay live after tmux selects a different pane.
    current = _rotation_active_panes(launches)
    return {
        name: (revision, current[name])
        for name, fields in launches.items()
        if current.get(name) == sessions[name]
        and (revision := _action_launch_revision(fields, births)) is not None
    }


def _codex_process_alive(
    pane_pid: object,
    process_tree: tuple[dict[int, str], dict[int, list[int]]] | None,
) -> bool | None:
    return _agent_process_alive(pane_pid, process_tree, "codex-cli")


# --------------------------------------------------------------------------- #
# ORRERY Mail SQLite (read-only)
# --------------------------------------------------------------------------- #
class _ClosingConnection(sqlite3.Connection):
    """sqlite connection whose context manager also releases the file handle.

    ``sqlite3.Connection.__exit__`` only commits or rolls back; it does not
    close the connection.  Dashboard request handlers intentionally use
    ``with _db()`` throughout, so make that spelling safe by construction.
    Explicit ``con = _db(); con.close()`` callers remain supported as well.
    """

    mail_project_id: int | None = None

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            return super().__exit__(exc_type, exc_value, traceback)
        finally:
            self.close()


def _db():
    con = sqlite3.connect(
        f"file:{DB_PATH}?mode=ro",
        uri=True,
        timeout=2,
        factory=_ClosingConnection,
    )
    if _INSTANCE_SCOPE is not None:
        try:
            # Verify within the snapshot used by the queries that follow.
            con.execute("BEGIN")
            identity = con.execute("SELECT instance_id FROM mail_instances WHERE id=1").fetchone()
            mode = con.execute("SELECT value FROM namespace_metadata WHERE key='scope_mode'").fetchone()
            projects = con.execute("SELECT id, human_key FROM projects LIMIT 2").fetchall()
            if (identity != (_INSTANCE_SCOPE.mail_instance_id,) or mode != ("instance",)
                    or len(projects) != 1 or projects[0][1] != _INSTANCE_SCOPE.canonical_project_key):
                raise sqlite3.OperationalError("Dashboard Mail instance scope mismatch")
            con.mail_project_id = projects[0][0]
            con.mail_instance_id = identity[0]
        except sqlite3.Error:
            con.close()
            raise
    return con


class _RegistrationIndex:
    """Every agent registration, read with one query for one poll.

    A graph or agents poll looked registrations up per row, opening SQLite
    once or twice per row: about 3,400 connections, each parsing the schema,
    for 2,000 rows (AUDIT 2026-10-01). The index answers the same questions
    as the per-row queries, in the same order, from a single read.
    """

    def __init__(self) -> None:
        self.loaded = False
        self.usable = False
        self.by_name: dict[str, int] = {}
        self.by_project: dict[tuple[str, str], sqlite3.Row] = {}
        self.project_by_name: dict[str, str | None] = {}

    def load(self) -> bool:
        if self.loaded:
            return self.usable
        self.loaded = True
        if not os.path.isfile(DB_PATH):
            return False
        try:
            with _db() as con:
                con.row_factory = sqlite3.Row
                rows = con.execute(
                    "SELECT a.id, a.name, a.program, a.model, a.task_description, "
                    "p.human_key FROM agents a LEFT JOIN projects p ON a.project_id=p.id "
                    "ORDER BY a.last_active_ts DESC"
                ).fetchall()
        except sqlite3.Error:
            return False
        for row in rows:
            # First in last_active_ts DESC order wins, as with LIMIT 1.
            self.by_name.setdefault(row["name"], int(row["id"]))
            # A name shared by projects is not evidence of one project's live row.
            name, project = row["name"], row["human_key"]
            if name not in self.project_by_name:
                self.project_by_name[name] = project
            elif self.project_by_name[name] != project:
                self.project_by_name[name] = None
            if row["human_key"] is not None:
                self.by_project.setdefault((row["human_key"], row["name"]), row)
        self.usable = True
        return True


_REGISTRATION_BATCH = threading.local()


@contextlib.contextmanager
def _registration_batch(*, enabled: bool = True, snapshot: _RegistrationIndex | None = None):
    """Within this block, registration lookups on this thread share one read.

    Deferred display work can reuse an already loaded snapshot. Actions
    re-read the database themselves."""
    previous = getattr(_REGISTRATION_BATCH, "index", None)
    _REGISTRATION_BATCH.index = (snapshot or previous or _RegistrationIndex()) if enabled else None
    try:
        yield
    finally:
        _REGISTRATION_BATCH.index = previous


def _batched_registrations() -> _RegistrationIndex | None:
    index = getattr(_REGISTRATION_BATCH, "index", None)
    return index if index is not None and index.load() else None


class _RotationAnswerExpired(Exception):
    """A roster's opt-in evidence changed before delivery."""


@dataclass
class _RosterFlight:
    answer: Future
    waiters: int = 0


@dataclass
class _RosterQueue:
    active: bool = False
    queued: _RosterFlight | None = None


class _RosterReuse:
    """Serialize captures per query and group requests before each capture."""

    WAIT_LIMIT = _DisplayReuse.WAIT_LIMIT

    def __init__(self):
        self._lock = threading.Lock()
        self._ready = threading.Condition(self._lock)
        self._generation = 0
        self._queues: dict[tuple, _RosterQueue] = {}

    def invalidate(self):
        with self._lock:
            # An active capture still owns its slot while the new generation waits.
            self._generation += 1

    def capture(self, key, compute, *, deadline):
        generation = None
        with self._ready:
            queue = self._queues.setdefault(key, _RosterQueue())
            if queue.queued is None:
                queue.queued = _RosterFlight(Future())
            flight = queue.queued
            flight.waiters += 1
            try:
                while queue.queued is flight:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise _DisplayBusy()
                    if not queue.active:
                        # Close admission before observing any inputs. A later
                        # request joins the next batch, including during projection.
                        queue.queued = None
                        queue.active = True
                        generation = self._generation
                        break
                    self._ready.wait(timeout=remaining)
            finally:
                flight.waiters -= 1
                if queue.queued is flight and not flight.waiters:
                    queue.queued = None
                    if not queue.active:
                        del self._queues[key]

        if generation is not None:
            try:
                with _fresh_roster_observation_scope():
                    answer = compute()
                flight.answer.set_result((generation, answer))
            except BaseException as error:
                flight.answer.set_exception(error)
            finally:
                with self._ready:
                    queue.active = False
                    if queue.queued is None:
                        del self._queues[key]
                    self._ready.notify_all()

        if not wait((flight.answer,), timeout=max(0, deadline - time.monotonic())).done:
            raise _DisplayBusy()
        return flight.answer.result()


def _is_live_roster_row(row: dict) -> bool:
    """Select live agents, with a verified Mail ID for instance rows."""
    if "mail_agent_id" in row and row["mail_agent_id"] is None:
        return False
    return bool(row.get("running") or row.get("category") == "agent") \
        and row.get("category") != "warmup"


def _roster_reuse_key(reuse, history_days, scope):
    if scope == "live" and isinstance(reuse, _RosterReuse):
        return ("agents", history_days, "live")
    return ("agents", history_days)


def _roster_response_body(reuse, history_days, scope, *, rotation=False, startup=None):
    """Keep deferred enrichment inside the display generation contract.

    An answer can be invalidated after capture returns but before its lazy
    history is ready. Never return a projection of that invalidated answer.
    """
    if scope != "live" or history_days != HISTORY_DAYS_DEFAULT or rotation:
        startup = None

    deadline = time.monotonic() + reuse.WAIT_LIMIT
    key = _roster_reuse_key(reuse, history_days, scope)

    def compute():
        if rotation:
            return _AgentsAnswer(history_days, live_first=True, rotation=True)
        return _AgentsAnswer(history_days, scope == "live")

    while True:
        if startup is None:
            generation, answer = reuse.capture(key, compute, deadline=deadline)
        else:
            generation, answer = startup.capture_request(reuse, key, compute, deadline=deadline)
            startup = None
        with reuse._lock:
            current = generation == reuse._generation
        if current:
            try:
                body = answer.body(scope, deadline=deadline)
            except _RotationAnswerExpired:
                if isinstance(reuse, _DisplayReuse):
                    reuse.discard(key, answer)
            else:
                with reuse._lock:
                    if generation == reuse._generation:
                        return body
        if time.monotonic() >= deadline:
            raise _DisplayBusy()


class _DeferredAgentRows(list):
    """A roster with historical details deferred until the full view is read."""

    def __init__(self, rows, complete):
        super().__init__(rows)
        self.complete = complete


class _AgentsAnswer:
    """One legacy /api/agents computation, serialized at most once per scope.

    `scope=live` carries the live rows unchanged plus `retired`, the names
    the full answer marks retired (a client unpins those). Any other scope,
    or none, returns the full payload. Both views include `ts`, `history_days`
    and the Dashboard's `project_key`; each row retains the nullable
    `project_key` supplied by build_agents(). Scope selection filters live
    rows, not projects.
    """

    rotation = None

    def __init__(self, history_days: float | None, live_first: bool = False, *, rotation: bool = False) -> None:
        defer = live_first
        if rotation:
            self.rotation = context_rotation_evidence.Evidence(
                RUNTIME_DIR, open_mail=_db, read_private=_card_private_mapping,
                read_claude=context_observation.claude_context, read_launches=_rotation_launch_revisions,
                read_panes=_rotation_active_panes, clock=time.time,
            )
        with _display_observation_scope():
            self.payload = {"ts": int(time.time()), "history_days": history_days}
            if self.rotation is not None:
                self.payload.update(
                    agents=build_agents(history_days, defer_history=defer, rotation_evidence=self.rotation),
                    context_rotation_evidence_version=context_rotation_evidence.VERSION,
                )
            else:
                self.payload["agents"] = (build_agents(history_days, defer_history=True)
                                          if defer else build_agents(history_days))
        if _INSTANCE_SCOPE is None:
            self.payload.update(scope_mode="project", project_key=_project_key() or None)
        else:
            self.payload.update(scope_mode="instance", mail_instance_id=_INSTANCE_SCOPE.mail_instance_id)
        self._lock = threading.Lock()
        self._bodies: dict[str, bytes] = {}
        self._full_lock = threading.Lock()

    def body(self, scope: str, *, deadline: float | None = None) -> bytes:
        scope = "live" if scope == "live" else ""
        if self.rotation is not None:
            payload = self._view("live")
            rows = self.rotation.current_rows(payload["agents"], payload["ts"])
            if rows is None:
                raise _RotationAnswerExpired()
            payload["agents"] = rows
            return json.dumps(payload, ensure_ascii=False).encode()
        # Do not hold the serialization lock while enriching historical rows:
        # live followers can still consume the original lightweight snapshot.
        if scope != "live" and isinstance(self.payload["agents"], _DeferredAgentRows):
            timeout = _DisplayReuse.WAIT_LIMIT if deadline is None else max(0, deadline - time.monotonic())
            if not self._full_lock.acquire(timeout=timeout):
                raise _DisplayBusy()
            try:
                rows = self.payload["agents"]
                if isinstance(rows, _DeferredAgentRows):
                    completed = rows.complete()
                    with self._lock:
                        self.payload["agents"] = completed
            finally:
                self._full_lock.release()
        with self._lock:
            body = self._bodies.get(scope)
            if body is None:
                body = json.dumps(self._view(scope), ensure_ascii=False).encode()
                self._bodies[scope] = body
            return body

    def _view(self, scope: str) -> dict:
        payload = self.payload
        if scope == "live":
            rows = payload["agents"]
            payload = {
                **payload,
                "scope": "live",
                "agents": [row for row in rows if _is_live_roster_row(row)],
                "retired": [row["name"] for row in rows if row.get("category") == "retired"],
            }
        if payload.get("scope_mode") == "instance":
            # Deferred card enrichment still needs each row's internal project.
            return {**payload, "agents": [{key: value for key, value in row.items() if key != "project_key"}
                                          for row in payload["agents"]]}
        return payload


# Polls can reuse a stopped conversation binding for the same Mail registration.
# Known limit: a resume followed by an exit that happens outside this server's
# POST routes does not drop the memo, so for at most this many seconds plus
# a display refresh and its reuse window, a stopped row can still show its
# previous binding.
_STOPPED_BINDING_REUSE_SECONDS = 30.0


_AGENTS_REUSE = _RosterReuse()
_AGENTS_ROTATION_REUSE = _RosterReuse()
_GRAPH_REUSE = _DisplayReuse(4.0)
_STOPPED_BINDING_REUSE = _TimedReuse(_STOPPED_BINDING_REUSE_SECONDS)

_TURN_STALL_STARTUP_GRACE = 0.25
_TURN_STALL_INTERVAL = 20


class _TurnStallStartup:
    """Share the first ordinary live poll with the first stalled-turn scan."""

    def __init__(self):
        self._lock = threading.Lock()
        self._started = threading.Event()
        self._answer = Future()
        self._monitor_is_capturing = False

    def capture_request(self, reuse, key, compute, *, deadline):
        with self._lock:
            first = not self._started.is_set()
            self._started.set()
            # After the grace period the monitor can own the default capture.
            # A matching request can join it while it is still in flight.
            join = (self._monitor_is_capturing and reuse is _AGENTS_REUSE
                    and key == _roster_reuse_key(reuse, HISTORY_DAYS_DEFAULT, "live")
                    and not self._answer.done())
        if join:
            if not wait((self._answer,), timeout=max(0, deadline - time.monotonic())).done:
                raise _DisplayBusy()
            result = self._answer.result()
            if result is not None:
                return result[1:]
        capture = functools.partial(reuse.capture, key, compute, deadline=deadline)
        return self._publish(reuse, capture) if first else capture()

    def first_rows(self, stop):
        started = time.monotonic()
        self._started.wait(_TURN_STALL_STARTUP_GRACE)
        grace = min(time.monotonic() - started, _TURN_STALL_STARTUP_GRACE)
        if stop.is_set():
            self.stop()
            return None, grace
        with self._lock:
            self._monitor_is_capturing = not self._started.is_set()
            self._started.set()
        reuse = _AGENTS_REUSE
        if self._monitor_is_capturing:
            self._publish(reuse, lambda: reuse.capture(
                _roster_reuse_key(reuse, HISTORY_DAYS_DEFAULT, "live"),
                lambda: _AgentsAnswer(HISTORY_DAYS_DEFAULT, live_first=True),
                deadline=time.monotonic() + reuse.WAIT_LIMIT,
            ))
        if wait((self._answer,), timeout=reuse.WAIT_LIMIT).done:
            result = self._answer.result()
            if result is not None:
                source, generation, answer = result
                with source._lock:
                    if generation == source._generation:
                        return answer.payload["agents"], grace
        return None, grace

    def _publish(self, reuse, capture):
        result = None
        try:
            result = capture()
            return result
        finally:
            with self._lock:
                if not self._answer.done():
                    self._answer.set_result((reuse, *result) if result is not None else None)

    def stop(self):
        with self._lock:
            self._started.set()
            if not self._answer.done():
                self._answer.set_result(None)


def _copy_roster_value(value):
    if type(value) is dict:
        copied = value.copy()
        for key, item in value.items():
            if type(item) in (dict, list, tuple):
                copied[key] = _copy_roster_value(item)
        return copied
    if type(value) is list:
        return [_copy_roster_value(item) for item in value]
    if type(value) is tuple:
        return tuple(map(_copy_roster_value, value))
    return value


class _RosterFieldCache(_VersionedDisplayCache):
    """Keep nested row data independent of producers and callers."""

    def get(self, key, version, compute):
        saved = super().get(key, version, lambda: _copy_roster_value(compute()))
        return _copy_roster_value(saved)


class _StoppedBindingCache:
    """Bounded cache of stopped-row history bindings keyed on their files."""

    def __init__(self, max_entries: int):
        self._max_entries = max_entries
        self._entries: OrderedDict = OrderedDict()
        self._lock = threading.Lock()
        self._generation = 0

    def get(self, key, version_for, compute, *, fs=None, cacheable=None):
        with self._lock:
            generation = self._generation
            entry = self._entries.get(key)
        if entry is not None:
            saved_ver, saved_result = entry
            if version_for(saved_result.get("transcript_path"), fs) == saved_ver:
                with self._lock:
                    if self._generation == generation and key in self._entries:
                        self._entries.move_to_end(key)
                return dict(saved_result)
        before = version_for(None, None)
        result = compute()
        if isinstance(result, dict) and (cacheable is None or cacheable(result)):
            after = version_for(result.get("transcript_path"), None)
            if before == version_for(None, None):
                with self._lock:
                    if self._generation == generation:
                        self._entries[key] = (after, dict(result))
                        self._entries.move_to_end(key)
                        if len(self._entries) > self._max_entries:
                            self._entries.popitem(last=False)
        return dict(result) if isinstance(result, dict) else result

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._entries.clear()


_STOPPED_BINDINGS = _StoppedBindingCache(4096)
_FINISHED_CARDS = _RosterFieldCache(2048)
_FINISHED_HARNESS_METADATA = _VersionedDisplayCache(2048)
_ROSTER_HISTORY_FILES = _VersionedDisplayCache(4096)
_FINISHED_CLAUDE_CWDS = _VersionedDisplayCache(2048)
_FINISHED_RESUME = _RosterFieldCache(2048)
_FINISHED_PERMISSION_CONTROLS = _RosterFieldCache(2048)
_LEGACY_CHILD_DISPLAY = _VersionedDisplayCache(2048)
_CLAUDE_CANDIDATE_INVENTORIES = _VersionedDisplayCache(4)


# These POSTs change nothing the roster or graph shows. A visible dashboard page
# renews its WSL lease every 15 seconds, so it must not empty their caches.
_DISPLAY_NEUTRAL_POSTS = frozenset({"/api/wsl-anchor/lease", "/api/jserr"})


def invalidate_display_reuse() -> None:
    """Drop whole answers and time-based reuse, including in-flight polls."""
    global _GRAPH_CACHE
    _DISPLAY_SESSION_OBSERVATION.invalidate()
    _AGENTS_REUSE.invalidate()
    _AGENTS_ROTATION_REUSE.invalidate()
    _card_local_tmux_value.cache_clear()
    with _parent_env_lock:
        _parent_env_memo.clear()
    for module_name in ("graph_data", "dashboard.graph_data"):
        module = sys.modules.get(module_name)
        if module is not None and hasattr(module, "forget_parents"):
            module.forget_parents()
    _GRAPH_CACHE = {}
    _GRAPH_REUSE.invalidate()
    _STOPPED_BINDING_REUSE.invalidate()
    _CLAUDE_SETTINGS_CACHE.invalidate()
    _clear_claude_transcript_reuse()
    claude_history.invalidate_roster_cache()
    # A POST still requires fresh registrations, annotations and live panes.
    # Stopped rows recheck ownership, file versions and deadlines on each poll.


def _with_registration_batch(function):
    """Run one display computation over a single registration read."""

    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _registration_batch():
            return function(*args, **kwargs)

    return wrapper


_RETIRED_AT_CACHE: dict[str, bool] = {}


def _has_retired_at() -> bool:
    """Does this ORRERY Mail's `agents` table have a `retired_at` column?

    The dashboard reads a database it does not own, at whatever version the
    operator installed. A tester running a forty-day-old ORRERY Mail has no such
    column, and every query naming it raised `OperationalError: no such column:
    a.retired_at` — which took out the whole card, and (before the descriptor
    fix) leaked the connection on the way out.

    Probe the schema rather than infer it from a version string: the column is
    what we actually depend on, and asking is cheap.
    """
    try:
        stamp = str(os.path.getmtime(DB_PATH))
    except OSError:
        return False
    cached = _RETIRED_AT_CACHE.get(stamp)
    if cached is not None:
        return cached
    con = None
    present = False
    try:
        con = _db()
        present = any(
            row[1] == "retired_at" for row in con.execute("PRAGMA table_info(agents)")
        )
    except Exception:
        present = False
    finally:
        if con is not None:
            con.close()
    _RETIRED_AT_CACHE.clear()
    _RETIRED_AT_CACHE[stamp] = present
    return present


def _retired_at_select(alias: str = "a") -> str:
    """`retired_at` where the column exists, a constant NULL where it does not.

    A schema without the column has no notion of retirement, so "nothing is
    retired" is the truthful answer, and every caller already handles NULL.
    """
    return f"{alias}.retired_at" if _has_retired_at() else "NULL AS retired_at"


def _retired_names(project_key: str) -> set[str]:
    """ORRERY Mail が retired と見なしている名前。列が無い版では空集合。

    ORRERY Mail は 24 時間無活動で agent を retire する。終了した session を
    片付けるぶんには妥当だが、**生きたまま idle だった常駐 agent** も巻き込む。
    そして retired agent は送信も自分の inbox 読取も素通りし、受信だけが黙って
    拒否されるので、当人も人間も気づけない。他 agent のメールが bounce して
    初めて分かる。
    """
    if not project_key or not _has_retired_at():
        return set()
    con = None
    try:
        con = _db()
        return {
            r[0] for r in con.execute(
                "SELECT a.name FROM agents a JOIN projects p ON p.id = a.project_id "
                "WHERE p.human_key = ? AND a.retired_at IS NOT NULL",
                (project_key,),
            )
        }
    except Exception:
        return set()
    finally:
        if con is not None:
            con.close()


_INSTRUCTION_MEMO: dict[tuple, dict] = {}


def _mail_db_signature(path: str | None = None) -> tuple | None:
    """Identity of the Mail database's committed content, or None to not reuse.

    The last-instruction query is the heaviest read of a roster build and is a
    pure function of that content. Reuse only when the database and its WAL are
    unchanged and have been quiet for two seconds, so a fresh write (whose
    mtime may not have moved enough to tell) always recomputes.
    """
    source = DB_PATH if path is None else path
    if not source:
        return None
    db_path = os.path.realpath(source)
    parts = []
    newest = 0.0
    for file in (db_path, db_path + "-wal"):
        try:
            info = os.stat(file)
        except FileNotFoundError:
            parts.append(None)
            continue
        except OSError:
            return None
        parts.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns))
        newest = max(newest, info.st_mtime)
    if parts[0] is None or time.time() - newest < 2.0:
        return None
    return (db_path, *parts)


def _instruction_chunks(names, limit):
    """Split requested names into IN() chunks below SQLite's bind limit.

    ``None`` means every recipient, which needs no bound names. A limit too
    small to chunk usefully falls back to the unfiltered indexed query; the
    caller still filters the rows it returns.
    """
    if names is None or limit <= 1:
        return ((),)
    size = min(450, limit)
    return tuple(names[start:start + size] for start in range(0, len(names), size))


def agentmail_state(*, instruction_names=None) -> tuple[dict, dict]:
    """Return registrations and latest instructions for requested session names.

    None preserves the original all-recipient query. An empty collection means
    the consumer does not use instructions at all.
    """
    agents: dict[str, dict] = {}
    instr: dict[str, dict] = {}
    if not os.path.exists(DB_PATH):
        return agents, instr
    con = None
    try:
        con = _db()
        con.row_factory = sqlite3.Row
        cur = con.cursor()

        agents.update(_mail_registrations(con))

        names = None if instruction_names is None else tuple(sorted(set(instruction_names)))
        if names == ():
            return agents, instr
        signature = _mail_db_signature()
        cache_key = (signature, names) if signature else None
        reused = _INSTRUCTION_MEMO.get(cache_key) if cache_key else None
        if reused is not None:
            return agents, {name: dict(value) for name, value in reused.items()}

        # The roster only exposes instruction fields for observed tmux
        # sessions, not stopped Mail-only agents. Restrict the inner aggregate
        # as well as its output, so recipient indexes can narrow the scan.
        # SQLite binds at most SQLITE_LIMIT_VARIABLE_NUMBER parameters, so split
        # a large roster into bounded chunks instead of one oversized IN.
        try:
            limit = con.getlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)
        except (AttributeError, sqlite3.Error):
            limit = 999
        requested = None if names is None else set(names)
        for params in _instruction_chunks(names, limit):
            recipient_join = (
                "JOIN agents a2 ON a2.id = mr2.agent_id" if params else ""
            )
            recipient_where = (
                "WHERE a2.name IN (" + ",".join("?" for _ in params) + ")" if params else ""
            )
            cur.execute(
                f"""
                SELECT a.name AS aname, m.subject, m.created_ts, m.importance,
                       sn.name AS sender
                FROM message_recipients mr
                JOIN agents a   ON a.id  = mr.agent_id
                JOIN messages m ON m.id  = mr.message_id
                JOIN agents sn  ON sn.id = m.sender_id
                JOIN (
                    SELECT mr2.agent_id, MAX(m2.created_ts) mc
                    FROM message_recipients mr2
                    JOIN messages m2 ON m2.id = mr2.message_id
                    {recipient_join}
                    {recipient_where}
                    GROUP BY mr2.agent_id
                ) last ON last.agent_id = mr.agent_id AND last.mc = m.created_ts
                """,
                params,
            )
            for r in cur:
                if requested is not None and r["aname"] not in requested:
                    continue
                instr[r["aname"]] = {
                    "subject": r["subject"],
                    "sender": r["sender"],
                    "importance": r["importance"],
                    "ts": _iso_to_epoch(r["created_ts"]),
                }
        if cache_key and _mail_db_signature() == signature:
            _INSTRUCTION_MEMO.clear()
            _INSTRUCTION_MEMO[cache_key] = {name: dict(value) for name, value in instr.items()}
    except Exception:
        pass
    finally:
        if con is not None:
            con.close()
    return agents, instr


@functools.lru_cache(maxsize=16384)
def _iso_to_epoch(s: str | None) -> int:
    if not s:
        return 0
    try:
        s = s.replace("T", " ").split("+")[0].strip()
        if "." in s:
            s = s.split(".")[0]
        if len(s) == 19 and s[4] == s[7] == "-" and s[10] == " " and s[13] == s[16] == ":":
            dt = datetime.fromisoformat(s)
        else:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return int(dt.replace(tzinfo=timezone.utc).timestamp())
    except Exception:
        return 0


# --------------------------------------------------------------------------- #
# 合成
# --------------------------------------------------------------------------- #
PENDING_RE = re.compile(r"^pending-\d+$")
# Claude Code native binary の pane_current_command（例 "2.1.259"）
_VERSION_CMD_RE = re.compile(r"^\d+\.\d+\.\d+$")


def classify(name: str, cmd: str, title: str, in_mail: bool,
             program: str | None = None,
             agent_alive: bool | None = None) -> str:
    if name in INFRA_NAMES:
        return "infra"
    if name in WARMUP_NAMES:
        return "warmup"
    if program in harness_runtime.HARNESSES and in_mail:
        return 'finished' if agent_alive is False else 'agent'
    glyph = bool(title) and _is_activity_glyph(title[0])
    # Claude Code 2.1.26x の native バイナリは pane_current_command を
    # "2.1.259" のようなバージョン文字列で報告する（2026-09-05 Pro 実測:
    # ProOpus / ProSonnet / SeminarBot がいずれも "2.1.259"）。node / claude
    # のどちらにも一致しないため、glyph の無い待機中に finished へ落ちていた。
    claude = cmd in ("node", "claude") or bool(_VERSION_CMD_RE.match(cmd or "")) or glyph
    # Codex and Claude both sit behind a shell wrapper, so pane_current_command
    # alone cannot distinguish a live TUI from the shell-only husk left after
    # exit. A measured process tree (any registered program) is authoritative.
    # If measurement is unavailable, fall back to the cmd + glyph reading
    # above, and for Codex to the historical registration + tmux rule rather
    # than turning a possibly-live agent into FINISHED.
    if in_mail and agent_alive is True:
        claude = True
    elif in_mail and agent_alive is False:
        claude = False
    elif program and program.startswith("codex") and in_mail and not claude:
        claude = True
    # ※ 「program=claude-code で登録済み＋tmux 生存なら agent」という Codex 式の
    # fallback は入れない。Claude は REPL が終了すると pane が zsh に戻るので、
    # その規則だと「登録は残るが REPL は死んだ」= finished を表現できなくなる
    # （dashboard-demo の Calm-Turing がまさにその状態で、PR #6 の fallback で
    # 崩れた）。真因はバージョン文字列の cmd なので、上の判定だけで足りる。
    if PENDING_RE.match(name):
        return "unnamed" if claude else "idle"
    if claude:
        return "agent"
    if in_mail:
        # ORRERY Mail に登録が残るが claude プロセスが生きていない
        # = exit 済みでセッションだけ残骸として残っている
        return "finished"
    return "idle"


HISTORY_DAYS_DEFAULT = 30.0


def _owned_private_json(path: pathlib.Path, *, limit: int = 1_048_576) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) & 0o077
        ):
            raise ValueError("unsafe private JSON")
        raw = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(raw) > limit:
        raise ValueError("private JSON too large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("private JSON object required")
    return value


def _owned_private_dot_json(path: pathlib.Path, *, limit: int = 1_048_576) -> dict:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ValueError("unsafe dot runtime manifest")
        raw = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(raw) > limit:
        raise ValueError("dot runtime manifest too large")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("dot runtime manifest object required")
    return value


_EVENT_SINK_PROVIDERS = {"orrery-dot": "dot", "orrery-muse": "muse"}


def _dot_bridge_manifests(exclude_paths: set[str] | None = None) -> list[tuple[str, pathlib.Path, dict]]:
    """Validated event-sink runtime manifests under RUNTIME_DIR/persistent."""
    project_key = _project_key()
    if not project_key:
        return []
    directory = pathlib.Path(RUNTIME_DIR) / "persistent"
    if directory.is_symlink():
        return []
    try:
        entries = sorted(directory.glob("*.json"))
    except OSError:
        return []
    if not entries:
        return []
    candidates: list[tuple[str, pathlib.Path, dict]] = []
    for path in entries:
        try:
            if path.is_symlink():
                continue
            if exclude_paths and os.path.realpath(path) in exclude_paths:
                continue
            value = _owned_private_dot_json(path)
        except (OSError, ValueError, json.JSONDecodeError):
            continue
        name = value.get("name")
        saved_project = value.get("project_key")
        project_matches = (
            isinstance(saved_project, str)
            and (_INSTANCE_SCOPE.project_matches(saved_project, project_key)
                 if _INSTANCE_SCOPE is not None else saved_project == project_key)
        )
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]+", name)
            or path.name != f"{name}.json"
            or value.get("kind") != "orrery-persistent-runtime-v1"
            or value.get("interaction") != "event-sink"
            or value.get("bridge_contract") != "orrery-event-sink-v1"
            or not project_matches
            or not isinstance(value.get("server_instance_id"), str)
            or not value.get("server_instance_id")
        ):
            continue
        agent_id = value.get("agent_id")
        pid = value.get("pid")
        if (
            type(agent_id) is not int
            or type(pid) is not int
            or not 0 < pid < 2**31
        ):
            continue
        candidates.append((name, path, value))
    if not candidates:
        return []
    try:
        with _db() as connection:
            instance_row = connection.execute(
                "SELECT instance_id FROM mail_instances WHERE id = 1"
            ).fetchone()
            agent_rows = connection.execute(
                """
                SELECT a.id, a.name
                  FROM agents a
                  JOIN projects p ON p.id = a.project_id
                 WHERE p.human_key = ?
                """,
                (project_key,),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return []
    if (
        instance_row is None
        or not isinstance(instance_row[0], str)
        or not instance_row[0]
    ):
        return []
    server_instance_id = instance_row[0]
    valid_agents = {
        (row[0], row[1])
        for row in agent_rows
        if type(row[0]) is int and isinstance(row[1], str)
    }
    manifests: list[tuple[str, pathlib.Path, dict]] = []
    for name, path, value in candidates:
        if (
            value.get("server_instance_id") != server_instance_id
            or (value["agent_id"], name) not in valid_agents
        ):
            continue
        manifests.append((name, path, value))
    return manifests


def _persistent_profiles() -> dict[str, list[dict]]:
    """Return validated persistent profiles for display and bridge liveness.

    ``surface`` describes the display/runtime carrier (tmux, Codex App) and is
    independent of the profile. Manifest paths and agent IDs are internal fields.
    """
    project_key = _project_key()
    if not project_key:
        return {}
    root = pathlib.Path(PERSISTENT_PROFILES_DIR)
    try:
        entries = list(root.glob("*.json"))
    except OSError:
        return {}
    if not entries:
        return {}
    try:
        with _db() as connection:
            instance_row = connection.execute(
                "SELECT instance_id FROM mail_instances WHERE id = 1"
            ).fetchone()
            agent_rows = connection.execute(
                """
                SELECT a.id, a.name
                  FROM agents a
                  JOIN projects p ON p.id = a.project_id
                 WHERE p.human_key = ?
                """,
                (project_key,),
            ).fetchall()
    except (OSError, sqlite3.Error):
        return {}
    if (
        instance_row is None
        or not isinstance(instance_row[0], str)
        or not instance_row[0]
    ):
        return {}
    server_instance_id = instance_row[0]
    valid_agents = {
        (row[0], row[1])
        for row in agent_rows
        if type(row[0]) is int and isinstance(row[1], str)
    }

    profiles: dict[str, list[dict]] = defaultdict(list)
    for path in entries:
        try:
            value = _owned_private_json(path)
        except (OSError, RuntimeError, ValueError):
            continue
        if value.get("kind") != "orrery-persistent-agent-v1":
            continue
        name = value.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
            continue
        agent_id = value.get("agent_id")
        interaction = value.get("interaction")
        saved_project = value.get("project_key")
        project_matches = (
            _INSTANCE_SCOPE.project_matches(saved_project, project_key)
            if _INSTANCE_SCOPE is not None and interaction == "headless"
            else saved_project == project_key
        )
        if (
            type(agent_id) is not int
            or (agent_id, name) not in valid_agents
            or not project_matches
        ):
            continue
        provider = value.get("provider")
        if (
            not isinstance(provider, str)
            or provider not in {"claude", "codex"}
            or value.get("parentless") is not True
            or value.get("lifecycle") != "persistent"
            or not isinstance(interaction, str)
            or interaction not in {"interactive", "headless"}
        ):
            continue
        connection_value = value.get("connection")
        if not isinstance(connection_value, str) or not connection_value:
            continue
        try:
            connection_path = (path.parent / Path(os.path.expandvars(connection_value)).expanduser()).absolute()
            authority = _owned_private_json(connection_path)
        except (OSError, RuntimeError, ValueError):
            continue
        if (authority.get("kind") != "orrery-mail-connection-v1"
                or authority.get("expected_server_instance_id") != server_instance_id):
            continue

        profile = {
            "profile_provider": provider,
            "parentless": True,
            "lifecycle": "persistent",
            "interaction": interaction,
        }
        if interaction == "headless":
            profile.update(agent_id=agent_id, profile_path=path.absolute(),
                           server_instance_id=server_instance_id, project_key=saved_project)
            runtime_dir = authority.get("runtime_dir")
            if isinstance(runtime_dir, str) and runtime_dir:
                try:
                    runtime_path = connection_path.parent / Path(os.path.expandvars(runtime_dir)).expanduser()
                    profile["manifest_path"] = runtime_path / "persistent" / f"{name}.json"
                except RuntimeError:
                    pass  # An unresolved runtime path cannot supply liveness.
        profiles[name].append(profile)
    return dict(profiles)


def _persistent_profile_display(profiles: list[dict], *, bridge_running: bool = False) -> dict:
    if bridge_running:
        return next((profile for profile in reversed(profiles) if profile["interaction"] == "headless"), {})
    project_key = _project_key()
    return next((profile for profile in reversed(profiles)
                 if profile.get("project_key", project_key) == project_key), {})


def _persistent_bridge_manifests(name: str, profiles: list[dict]) -> Iterator[tuple[Path, dict]]:
    """Yield each distinct manifest that matches a verified profile."""
    by_path: dict[str, list[dict]] = defaultdict(list)
    for profile in profiles:
        path = profile.get("manifest_path")
        if path is not None:
            try:
                by_path[os.path.realpath(path)].append(profile)
            except (OSError, ValueError):
                continue

    for candidates in by_path.values():
        path = candidates[0]["manifest_path"]
        try:
            manifest = _owned_private_json(path)
        except (OSError, RuntimeError, ValueError):
            continue
        pid = manifest.get("pid")
        saved_path = manifest.get("profile_path")
        if (manifest.get("kind") != "orrery-persistent-runtime-v1"
                or manifest.get("interaction") != "headless" or manifest.get("name") != name
                or type(manifest.get("agent_id")) is not int
                or type(pid) is not int or not 0 < pid < 2**31
                or not isinstance(saved_path, str)):
            continue
        identity_fields = ("agent_id", "project_key", "server_instance_id")
        if not any(agent_process.same_path(saved_path, profile["profile_path"])
                   and all(manifest.get(field) == profile[field] for field in identity_fields)
                   for profile in candidates):
            continue
        yield path, manifest


def _live_persistent_pids(pids: set[int]) -> set[int]:
    if not pids or not hasattr(os, "getuid"):
        return set()
    try:
        result = subprocess.run(["ps", "-axo", "pid=,uid=,stat="],
                                capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return set()
    if result.returncode:
        return set()

    uid = str(os.getuid())
    live = set()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) != 3 or fields[1] != uid or fields[2].startswith(("Z", "X")):
            continue
        if fields[0].isascii() and fields[0].isdigit():
            pid = int(fields[0])
            if pid in pids:
                live.add(pid)
    return live


@dataclass(frozen=True)
class _RunningPersistentBridge:
    agent_id: int
    pid: int
    dot: bool = False


def _verified_persistent_bridges(profiles: dict[str, list[dict]]) -> dict[str, list[_RunningPersistentBridge]]:
    """Return all live bridges with matching launcher markers for each name."""
    manifests = {
        name: list(_persistent_bridge_manifests(
            name, [profile for profile in records if profile["interaction"] == "headless"],
        ))
        for name, records in profiles.items()
    }
    headless_paths = set()
    for candidates in manifests.values():
        for path, _manifest in candidates:
            try:
                headless_paths.add(os.path.realpath(path))
            except (OSError, ValueError):
                continue
    dot_manifests = _dot_bridge_manifests(headless_paths)
    live = _live_persistent_pids({
        manifest["pid"] for candidates in manifests.values() for _, manifest in candidates
    } | {manifest["pid"] for _, _, manifest in dot_manifests})
    bridges: dict[str, list[_RunningPersistentBridge]] = defaultdict(list)
    for name, candidates in manifests.items():
        for path, manifest in candidates:
            pid = manifest["pid"]
            if pid in live and agent_process.environment_matches(pid, {
                "AGENTSTACK_PERSISTENT_PROFILE": manifest["profile_path"],
                "AGENTSTACK_PERSISTENT_RUNTIME_MANIFEST": str(path),
            }) is True:
                bridges[name].append(_RunningPersistentBridge(manifest["agent_id"], pid))
    for name, path, manifest in dot_manifests:
        pid = manifest["pid"]
        if pid in live and agent_process.environment_matches(pid, {
            "ORRERY_DOT_RUNTIME_MANIFEST": os.path.realpath(path),
        }) is True:
            bridges[name].append(_RunningPersistentBridge(manifest["agent_id"], pid, dot=True))
    return dict(bridges)


def _running_persistent_bridges(profiles: dict[str, list[dict]]) -> dict[str, _RunningPersistentBridge]:
    """Use a bridge for display only when its live process is unambiguous."""
    return {name: matches[0] for name, matches in _verified_persistent_bridges(profiles).items()
            if len(matches) == 1}


def _bridge_pid_in_pane(pid: int, session: dict, process_tree) -> bool:
    """Check the active pane process and its descendants for a verified PID."""
    root = session.get("pane_pid")
    if not root or process_tree is None:
        return False
    names, children = process_tree
    if root not in names or pid not in names:
        return False
    pending, seen = [root], set()
    while pending:
        current = pending.pop()
        if current == pid:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(children.get(current, ()))
    return False


def _persistent_bridges_for_display(bridges: dict[str, _RunningPersistentBridge], sessions: dict,
                                    process_tree) -> dict[str, _RunningPersistentBridge]:
    return {
        name: bridge for name, bridge in bridges.items()
        if name not in sessions or _bridge_pid_in_pane(bridge.pid, sessions[name], process_tree)
    }


def _parse_history_days(raw: str | None) -> float | None:
    """`?days=` of /api/agents → days as float, None for the whole history.

    Anything unparsable or non-positive falls back to the 30-day default so a
    typo in the URL never widens the roster to every agent ever registered."""
    text = (raw or "").strip().lower()
    if text == "all":
        return None
    try:
        days = float(text)
    except ValueError:
        return HISTORY_DAYS_DEFAULT
    if not math.isfinite(days) or days <= 0:
        return HISTORY_DAYS_DEFAULT
    return days


def _history_cutoff(days: float | None, *, live_ids: tuple[int, ...] = ()) -> tuple[str, tuple]:
    """SQL fragment + params that bound `agents.last_active_ts` to the window.

    `None` means no bound: the DECK's `all` history and the by-name lookups
    behind jump / kill / exit, which must find an agent however old it is."""
    if days is None:
        return "", ()
    window = (f"-{days:g} days",)
    if live_ids:
        placeholders = ",".join("?" for _ in live_ids)
        return f"AND (a.last_active_ts > datetime('now', ?) OR a.id IN ({placeholders}))", (*window, *live_ids)
    return "AND a.last_active_ts > datetime('now', ?)", window


def _tmux_row_state(name: str, s: dict, m: dict | None, process_tree) -> tuple[str, str, bool, dict | None]:
    """(program, category, running, watcher health) of one live tmux session.

    The DECK and by-name lookup share the provider process checks.
    """
    program = (m or {}).get("program") or ""
    if not program and s.get("mail_disabled") == "1" and s.get("claude_conversation_receipt"):
        # The owner may still be retired and absent from the active Mail roster.
        program = (_claude_registration(name) or {}).get("program", "")
    agent_alive = (
        _agent_process_alive(s.get("pane_pid"), process_tree, program)
        if m is not None
        else None
    )
    cat = classify(
        name, s["cmd"], s["title"], m is not None,
        program=program, agent_alive=agent_alive,
    )
    title = s["title"].strip()
    running = s["cmd"] in ("node", "claude") or (
        bool(title) and _is_activity_glyph(title[:1])
    )
    if agent_alive is not None:
        running = agent_alive
    elif program in harness_runtime.HARNESSES:
        running = False
    watcher_health = None
    if name == "mail-watcher":
        watcher_health = mail_watcher_health()
        running = bool(watcher_health.get("watcher_running"))
    # If process-tree measurement was unavailable, classify() preserves
    # the historical fail-safe category; keep running in sync with it.
    if not running and cat == "agent" and program not in harness_runtime.HARNESSES:
        running = True
    return program, cat, running, watcher_health


def _apply_codex_app_runtime(row: dict, runtime: dict) -> None:
    """Promote a gone Codex App agent from its provider-validated snapshot."""
    app_live = _codex_app_live(runtime)
    row.update(cmd="codex-app", live=app_live["live"],
               surface="codex-app", model=_display_gpt_model(runtime["model"]) or runtime["model"],
               model_raw=runtime["model"],
               provider=_provider_of(runtime["model"]))
    if app_live["running"]:
        row.update(category="agent", running=True,
                   act_state=app_live["act_state"])
    else:
        row.update(category="finished")


def _mail_registrations(con, name: str | None = None) -> dict[str, dict]:
    """The registration each name stands for: its unretired row with the
    latest activity, and on a tie the one registered last (highest id).

    agentmail_state() (the roster) and _mail_agent_for() (exit/kill/jump) both
    choose through this one query, so they cannot pick different rows of the
    same name -- on a tie they once did, and a live Codex looked finished to
    kill (#179 review). Not scoped to a project, as the roster never was.
    """
    retired_filter = "retired_at IS NULL" if _has_retired_at() else "1=1"
    rows = con.execute(
        f"""
        SELECT id, name, model, program, task_description, last_active_ts
        FROM agents WHERE {retired_filter} AND COALESCE(program, '') != 'peer-mail'{" AND name = ?" if name is not None else ""}
        ORDER BY name, last_active_ts, id
        """,
        (name,) if name is not None else (),
    ).fetchall()
    chosen: dict[str, dict] = {}
    for r in rows:  # ascending: the last row of a name is the one chosen
        chosen[r["name"]] = {
            "model": _display_model(r["model"]),
            "model_raw": r["model"],
            "program": r["program"],
            "task": r["task_description"] or "",
            "last_active": _iso_to_epoch(r["last_active_ts"]),
        }
        if _INSTANCE_SCOPE is not None:
            chosen[r["name"]]["mail_agent_id"] = r["id"]
    return chosen


def _mail_agent_for(name: str) -> dict | None:
    """agentmail_state()'s entry for one name, without reading every agent and
    the last instruction of each."""
    if not os.path.exists(DB_PATH):
        return None
    con = None
    try:
        con = _db()
        con.row_factory = sqlite3.Row
        return _mail_registrations(con, name).get(name)
    except sqlite3.Error:
        return None
    finally:
        if con is not None:
            con.close()


def lookup_agent(name: str, history_days: float | None = None, *, sessions: dict | None = None) -> dict | None:
    """Look up the terminal or provider status of one agent.

    Jump and Exit use this status to select their runtime. Kill also checks
    for a verified bridge before acting on a stopped row.

    `history_days` limits an agent without a tmux session to the same window
    as build_agents(history_days); the default, None, is the whole history."""
    s = (tmux_state() if sessions is None else sessions).get(name)
    if s is not None:
        m = _mail_agent_for(name)
        process_tree = _process_tree_snapshot() if m is not None else None
        program, cat, running, _ = _tmux_row_state(name, s, m, process_tree)
        row = {"name": name, "category": cat, "running": running,
               "attached": s["attached"], "program": program, "created": s["created"],
               **harness_runtime.metadata(RUNTIME_DIR, name, program)}
        if _INSTANCE_SCOPE is not None:
            row["mail_agent_id"] = m.get("mail_agent_id") if m is not None else None
        return row
    project_key = _project_key()
    if not project_key:
        return None
    con = None
    try:
        con = _db()
        con.row_factory = sqlite3.Row
        retired_flag = "a.retired_at IS NOT NULL" if _has_retired_at() else "0"
        cutoff_sql, cutoff_params = _history_cutoff(history_days)
        r = con.execute(
            f"""
            SELECT a.id, a.name, a.model, a.program, {retired_flag} AS retired
            FROM agents a JOIN projects p ON a.project_id = p.id
            WHERE p.human_key = ? AND a.name = ?
              AND COALESCE(a.program, '') != 'peer-mail'
              {cutoff_sql}
            ORDER BY a.last_active_ts DESC LIMIT 1
            """,
            (project_key, name, *cutoff_params),
        ).fetchone()
    finally:
        if con is not None:
            con.close()
    if r is None:
        return None
    row = {"name": name, "category": "retired" if r["retired"] else "gone",
           "running": False, "attached": False, "program": r["program"] or "",
           "model": r["model"], "mail_agent_id": r["id"]}
    runtime = None if r["retired"] else _codex_app_runtimes().get(name)
    if _INSTANCE_SCOPE is not None and runtime and not _instance_app_matches(runtime, r["id"], project_key):
        runtime = None
    if runtime:
        _apply_codex_app_runtime(row, runtime)
    row.update(harness_runtime.metadata(RUNTIME_DIR, name, row["program"]))
    return row


def _cached_binding_json(path: str, *, fs=None) -> dict:
    def read():
        try:
            with open(path, "rb") as stream:
                data = json.loads(stream.read(65537))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, RecursionError):
            return {}

    ver = (fs.version_reader(lambda: fs.file_version(path), lambda: file_version(path))
           if fs is not None else lambda: file_version(path))
    return _ROSTER_HISTORY_FILES.get(("binding-json", path), ver, read)


def _stopped_binding_version(program: str, name: str, reg: dict, *, claude_index,
                             transcript_path: str | None, fs=None) -> tuple:
    fv = fs.file_version if fs is not None else file_version
    di = fs.directory_identity if fs is not None else directory_identity
    rp = fs.realpath if fs is not None else os.path.realpath
    aid = reg["agent_id"]
    if program in {"claude", "claude-code"}:
        index_ver = getattr(claude_index, "version", None)
        rec = claude_index.records.get(aid) if claude_index is not None else None
        tpath = transcript_path or (rec.get("transcript_path") if isinstance(rec, dict) else None)
        return (index_ver, CLAUDE_PROJECTS, fv(tpath) if isinstance(tpath, str) else None)
    if program in {"codex", "codex-cli"}:
        launch_path = os.path.join(CODEX_LAUNCH_DIR, f"{aid}.json")
        index_path = os.path.join(SESSION_INDEX_DIR, f"{aid}.json")
        index_ver = fv(index_path)
        # The recorded path can reappear while a fallback is still readable.
        tpath = None
        if index_ver is not None:
            rec = _cached_binding_json(index_path, fs=fs)
            if isinstance(rec.get("transcript_path"), str):
                tpath = _resolve_codex_rollout(name, rec["transcript_path"])
        return (fv(launch_path), index_ver, tpath, fv(tpath) if tpath else None)
    install = os.environ.get("AGENTSTACK_HOME") or os.path.expanduser("~/.agentstack")
    local_conn = fv(os.path.join(install, "connections", "local.json"))
    if program == "dsh":
        index = os.path.join(RUNTIME_DIR, "dsh-history", f"{name}.json")
        index_ver = fv(index)
        launch = _cached_binding_json(index, fs=fs) if index_ver is not None else {}
        state_dir = launch.get("state_dir") if isinstance(launch.get("state_dir"), str) else None
        launch_id = launch.get("launch_id") if isinstance(launch.get("launch_id"), str) else None
        receipt_path = os.path.join(state_dir, "dsh-history.json") if state_dir else None
        receipt = fv(receipt_path) if receipt_path else None
        tpath = transcript_path
        if tpath is None and receipt is not None:
            claim = _cached_binding_json(receipt_path, fs=fs)
            if isinstance(claim.get("transcript_path"), str):
                tpath = claim["transcript_path"]
        lock = fv(os.path.join(state_dir, f"dsh-history-{launch_id}.lock")) if (state_dir and launch_id) else None
        conflict = fv(os.path.join(state_dir, f"dsh-history-{launch_id}.conflict")) if (state_dir and launch_id) else None
        return (di(RUNTIME_DIR), local_conn, index_ver, receipt, lock, conflict,
                fv(tpath) if tpath else None)
    if program == "hermes":
        children = os.path.join(RUNTIME_DIR, "child-agents")
        state_path = os.path.join(children, f"{name}.json")
        state_ver = fv(state_path)
        native_dir = _retained_display_state(state_path, fs=fs).native_dir if state_ver is not None else None
        native_vers = (tuple(fv(os.path.join(native_dir, f)) for f in ("input.json", "launch.json", "native-session.json"))
                       if native_dir else ())
        db_path = transcript_path
        if db_path is None and native_dir:
            source = _cached_binding_json(os.path.join(native_dir, "input.json"), fs=fs) if native_vers[0] is not None else {}
            proj = source.get("project_key") if isinstance(source.get("project_key"), str) else reg["project_key"]
            profiles = rp(os.path.join(install, "harnesses", "hermes", "profiles"))
            project_hash = hashlib.sha256(proj.encode()).hexdigest()
            db_path = os.path.join(profiles, "children", project_hash, name, "state.db")
        db_vers = (fv(db_path), fv(db_path + "-wal"), fv(db_path + "-journal")) if db_path else ()
        pending = (fv(os.path.join(children, f".{name}.registration-pending.json")),
                   fv(os.path.join(children, f".{name}.legacy-migration.json")))
        return (di(RUNTIME_DIR), local_conn,
                os.environ.get("AGENTSTACK_TOOLS_CHANGE_GENERATION", ""),
                state_ver, pending, native_dir, native_vers, db_vers)
    if program in agy_history.PROGRAMS:
        index = os.path.join(RUNTIME_DIR, "agy-history", f"{name}.json")
        index_ver = fv(index)
        launch = _cached_binding_json(index, fs=fs) if index_ver is not None else {}
        launch_id = launch.get("launch_id") if isinstance(launch.get("launch_id"), str) else None
        receipt_path = os.path.join(RUNTIME_DIR, "agy-history", f"{name}-{launch_id}.json") if launch_id else None
        proof_path = os.path.join(RUNTIME_DIR, "agy-history", f"{name}-{launch_id}.resume.json") if launch_id else None
        receipt = fv(receipt_path) if receipt_path else None
        proof = fv(proof_path) if proof_path else None
        tpath = transcript_path
        if tpath is None:
            active = receipt_path if receipt is not None else (proof_path if proof is not None else None)
            if active is not None:
                claim = _cached_binding_json(active, fs=fs)
                if isinstance(claim.get("transcript_path"), str):
                    tpath = claim["transcript_path"]
        return (di(RUNTIME_DIR), local_conn, index_ver, receipt, proof,
                fv(tpath) if tpath else None)
    return ()


def _history_binding_fields(row: dict, *, now: float, claude_index=None, session_state=None,
                            reuse_stopped: bool = False, include_activity: bool = False,
                            include_decode: bool = False, cache_files: bool = False,
                            versioned_stopped: bool = False, registration: dict | None = None,
                            fs=None) -> dict:
    """The conversation-record binding fields of one roster row.

    The single place build_agents() and history_binding_row() take them from,
    so the light route can never judge a binding differently from the roster.
    `reuse_stopped` lets the roster poll reuse the verdict of a row that is not
    running for a short while; the light route never does.
    """
    program = row.get("program")
    if (versioned_stopped and registration is not None and program and row.get("running") is False
            and session_state is None and row.get("category") in {"gone", "retired"}
            and not include_activity and not include_decode):
        key = (DB_PATH, row.get("mail_instance_id"), registration["project_key"], registration["agent_id"],
               registration["program"], registration.get("model"), row["name"], program, row.get("category"),
               row.get("created"), row.get("retired"), row.get("surface"),
               RUNTIME_DIR, SESSION_INDEX_DIR, CODEX_LAUNCH_DIR, CLAUDE_PROJECTS)
        cacheable = (None if program not in {"codex", "codex-cli"} else
                     lambda res: res.get("history_binding_reason_code") not in {"rollout_pending", "awaiting_hook"})
        return _STOPPED_BINDINGS.get(
            key,
            lambda tpath, cur_fs: _stopped_binding_version(
                program, row["name"], registration, claude_index=claude_index,
                transcript_path=tpath, fs=cur_fs),
            lambda: _history_binding_fields(
                row, now=now, claude_index=claude_index, session_state=None,
                reuse_stopped=False, include_activity=False, include_decode=False,
                cache_files=cache_files, versioned_stopped=False),
            fs=fs,
            cacheable=cacheable,
        )
    if program in agy_history.PROGRAMS:
        return agy_history.binding(RUNTIME_DIR, row["name"],
                                   _resume_registration(row["name"], agy_history.PROGRAMS), session_state,
                                   include_decode=include_decode)
    if reuse_stopped and program and row.get("running") is False:
        # A new Mail registration may have the same display name, category
        # and created=0. Check the poll's registration before reusing a path.
        owner = _resume_registration(row["name"], {program})
        if owner is not None:
            key = (DB_PATH, row.get("mail_instance_id"), owner["project_key"], owner["agent_id"],
                   row["name"], program, row.get("category"), row.get("created"))
            cached = _STOPPED_BINDING_REUSE.get(key)
            if cached is None:
                mark = _STOPPED_BINDING_REUSE.begin()
                cached = _history_binding_fields(row, now=now, claude_index=claude_index)
                _STOPPED_BINDING_REUSE.put(key, cached, mark)
            return dict(cached)
    if program in {"codex", "codex-cli"}:
        if cache_files:
            return _codex_history_binding(row["name"], now=now, cache_files=True)
        return _codex_history_binding(row["name"], now=now)
    if program in {"claude", "claude-code"}:
        if claude_index is None:
            claude_index = claude_history.ReceiptIndex(SESSION_INDEX_DIR)
        conversation_resume = None
        if row.get("running") and session_state and session_state.get("mail_disabled") == "1":
            receipt = session_state.get("claude_conversation_receipt")
            if receipt:
                conversation_resume = (session_state["session_id"], session_state["tmux_pid"], receipt)
        stopped = session_state is None and row.get("category") in {"gone", "retired"}
        return _claude_history_binding(row["name"], index=claude_index, stopped=stopped,
                                       session_created=row.get("created"), conversation_resume=conversation_resume)
    if program == "dsh":
        return _dsh_history_binding(row["name"], session_created=row.get("created"))
    if program == "hermes":
        return _hermes_history_binding(row["name"], session_created=row.get("created"),
                                       include_activity=include_activity, include_decode=include_decode)
    return {}


def _transcript_active_at(program: str, binding: dict, now: float) -> int:
    """Use only the transcript attributed to this conversation."""
    if binding.get("history_binding") != "bound":
        return 0
    if program == "hermes":
        # SQLite is shared by conversations; its mtime can belong to another one.
        stamp = binding.get("_transcript_activity")
    else:
        path = binding.get("transcript_path")
        if not path:
            return 0
        try:
            info = os.stat(path, follow_symlinks=False)
        except OSError:
            return 0
        stamp = info.st_mtime if stat.S_ISREG(info.st_mode) else None
    return int(stamp) if type(stamp) in (int, float) and 0 < stamp <= now else 0


_HISTORY_BINDING_PATH = re.compile(r"/api/agents/[^/]*/history-binding")
HISTORY_BINDING_FIELDS = (
    "name", "program", "category", "running", "created",
    "history_binding", "transcript_path", "history_binding_reason",
    "history_binding_reason_code", "history_session_id", "history_receipt_ts", "history_workspace",
)


@_with_registration_batch
def history_binding_row(name: str) -> dict | None:
    """One live-roster row's conversation binding, without the roster.

    The same verdict as that row of /api/agents?scope=live: lookup_agent()
    (the shared running/category judgement, the same history window) and
    _history_binding_fields(). No pane capture, no other agent's row. None
    when the name is not a live roster row (the cockpit treats that as
    agent_unavailable).
    """
    sessions = tmux_state()
    found = lookup_agent(name, HISTORY_DAYS_DEFAULT, sessions=sessions)
    if found is None or not _is_live_roster_row(found):
        return None
    found.setdefault("created", 0)
    session = sessions.get(name)
    now = time.time()
    if _INSTANCE_SCOPE is not None and session is not None:
        binding = _instance_pane_binding(found, session, found.get("mail_agent_id"), now=now)
        if binding is None:
            return None
    else:
        binding = _history_binding_fields(found, now=now, session_state=session)
    found.update(binding)
    return {key: found.get(key) for key in HISTORY_BINDING_FIELDS}


def _efficient_file_io_flag(name: str) -> bool | None:
    """Return the child launch efficient_file_io selection, or None when absent."""
    if not _valid(name):
        return None
    state = _read_card_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{name}.json")
    if not state or state.get("agent_name") != name:
        return None
    project = _project_key()
    if project and state.get("project_key") not in (None, project):
        return None
    tools = state.get("spawn_tools")
    value = tools.get("efficient_file_io") if isinstance(tools, dict) else None
    return value if type(value) is bool else None


def _card_private_mapping(path: Path, *, limit: int = 65536) -> dict:
    return _read_card_mapping(path, limit=limit) or {}


def _read_card_mapping(path: Path, *, limit: int = 65536) -> dict | None:
    try:
        if path.parent.is_symlink():
            return None
        raw = _read_private_regular(str(path), "Agent card metadata", limit)
        data = tomllib.loads(raw.decode()) if path.suffix == ".toml" else json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, dict) else None


def _is_legacy_child_state(state: dict, name: str, project_key: str) -> bool:
    return (state.get("agent_name") == name and state.get("project_key") == project_key
            and not {"agent_id", "program"}.issubset(state))


def _legacy_child_state(path: Path, project_key: str) -> dict:
    if not _valid(path.stem) or not project_key:
        return {}
    state = _card_private_mapping(path)
    return state if _is_legacy_child_state(state, path.stem, project_key) else {}


def _incomplete_legacy_resume_state(name: str, program: str) -> bool:
    path = Path(RUNTIME_DIR) / "child-agents" / f"{name}.json"
    if not os.path.lexists(path):
        return False
    state = _legacy_child_state(path, _project_key())
    # Claude's supported three-field migration still has its own proof and
    # credential checks. A two-field record provides no restorable ownership.
    return bool(state and not (program in {"claude", "claude-code"}
                               and set(state) == {"agent_name", "project_key", "registration_token"}))


def _unregistered_legacy_children(project_key: str, excluded: set[str], *, cutoff: float | None = None):
    """Display local records without introducing a Mail or launch identity."""
    if not project_key:
        return
    directory = Path(RUNTIME_DIR) / "child-agents"
    if directory.is_symlink():
        return
    registrations = _batched_registrations()

    def check(path, name):
        state = _read_card_mapping(path)
        return _is_legacy_child_state(state, name, project_key) if state is not None else None

    try:
        for path in directory.glob("*.json"):
            name = path.stem
            if (not _valid(name) or name in excluded
                    or (registrations is not None and (project_key, name) in registrations.by_project)):
                continue

            def version():
                return file_version(path)

            info = version()
            if info is None:
                continue
            stamp = info[3] / 1_000_000_000
            if cutoff is not None and stamp <= cutoff:
                continue
            if _LEGACY_CHILD_DISPLAY.get((path, project_key), version, lambda: check(path, name)):
                yield name, int(stamp)
    except OSError:
        return


def _effort_record(state: dict, name: str) -> dict:
    """One validated effort record (evidence, pending or capability)."""
    directory = state.get("harness_state_dir")
    if not isinstance(directory, str) or not os.path.isabs(directory):
        return {}
    try:
        raw = _read_private_regular(os.path.join(directory, name), "effort evidence", 4096)
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _effort_value(data: dict):
    value = data.get("value")
    if value is not None and (not isinstance(value, str)
                              or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value)):
        return None, False
    return value, True


def _effort_timestamp(value):
    if not isinstance(value, (int, float)):
        return None
    try:
        stamp = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return stamp if math.isfinite(stamp) else None


def _dsh_tui_effort(state: dict):
    """The dsh TUI's persisted /effort choice (`<state>/tui/effort.json`).

    dsh writes this itself when the user runs /effort in the pane. It is not
    the dashboard override (`<state>/effort.json`), so the dashboard's slider
    evidence wins when that override exists.
    """
    directory = state.get("harness_state_dir")
    if not isinstance(directory, str) or not os.path.isabs(directory):
        return None
    try:
        raw = _read_private_regular(
            os.path.join(directory, "tui", "effort.json"), "dsh effort preference", 4096,
            require_private=False)
        data = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return None
    value = data.get("effort") if isinstance(data, dict) else None
    if value is not None and (not isinstance(value, str)
                              or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value)):
        return None
    return value


def _effort_evidence(state: dict) -> dict:
    """The newer of pending and applied, with the plugin's confirmation.

    An idle child may take minutes to make its next request. A matching
    acknowledgment stays current for the lifetime of that override.
    """
    applied = _effort_record(state, "effort-applied.json")
    pending = _effort_record(state, "effort-pending.json")
    capability = _effort_record(state, "effort-capability.json")
    live = capability.get("version") == 1
    applied_value, applied_ok = _effort_value(applied)
    applied_at = _effort_timestamp(applied.get("at")) if applied_ok else None
    applied_revision = applied.get("revision") if isinstance(applied.get("revision"), int) else 0
    fresh_applied = applied_at is not None and time.time() - applied_at < 300
    pending_value, pending_ok = _effort_value(pending)
    pending_revision = pending.get("revision") if isinstance(pending.get("revision"), int) else 0
    pending_at = _effort_timestamp(pending.get("at")) if pending_ok else None
    if pending_at is not None and pending_revision > 0:
        if (applied_at is not None and applied_revision == pending_revision
                and applied_value == pending_value):
            return {"live": live, "kind": "applied", "value": applied_value, "at": applied_at}
        if applied_at is None or applied_revision <= pending_revision:
            return {"live": live, "kind": "pending", "value": pending_value, "at": pending_at}
    if fresh_applied:
        return {"live": live, "kind": "applied", "value": applied_value,
                "at": applied_at}
    return {"live": live, "kind": "", "value": None, "at": None}


@functools.lru_cache(maxsize=8)
def _effort_manifest(path, version):
    return _standard_catalog_module().CONNECTIONS["read_manifest"](path)


def _native_effort_levels(launch, *, live=True):
    manifest = None
    path = os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG")
    if path:
        try:
            version = file_version(path, follow_symlinks=True)
            manifest = _effort_manifest(path, version) if version is not None else None
        except (OSError, ValueError, KeyError, TypeError):
            pass
    catalog = _standard_catalog_module()
    if live:
        return catalog.native_live_efforts(manifest, launch)
    try:
        _, connection = catalog.CONNECTIONS["resolve_connection"](manifest, launch.get("backend_id"))
    except (OSError, ValueError, KeyError, TypeError):
        return None, None
    return catalog.declared_efforts(connection, launch.get("model"))


@functools.lru_cache(maxsize=2048)
def _decode_cached(kind, path, session_id, file_version):
    reader = decode_rate.claude if kind == "claude" else decode_rate.codex
    return reader(path, session_id)


def _decode_for(kind, path, session_id, *, fs=None):
    if not isinstance(path, str) or not path or not isinstance(session_id, str) or not session_id:
        return None
    if fs is not None:
        info = fs.file_version(path)
        if info is None:
            return None
        now = time.time()
        if not stat.S_ISREG(info[5]) or now - info[3] / 1_000_000_000 > decode_rate.FRESH_SECONDS:
            return None
        version = (info[0], info[1], info[3], info[4], info[2])
    else:
        try:
            info = os.stat(path, follow_symlinks=False)
        except (OSError, ValueError):
            return None
        now = time.time()
        if not stat.S_ISREG(info.st_mode) or now - info.st_mtime > decode_rate.FRESH_SECONDS:
            return None
        version = (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns, info.st_size)
    result = _decode_cached(kind, path, session_id, version)
    return result if result and decode_rate.is_fresh(result["at"], now) else None


def _decode_card(result, *, running):
    if not result:
        return {}
    return {"decode_tps": result["tps"], "decode_avg_tps": result["avg_tps"],
            "decode_source": result["source"], "decode_at": result["at"],
            "decode_active": running is True and result["active"],
            "decode_estimated": result["estimated"]}


def _decode_dsh(state, session_id):
    directory = state.get("harness_state_dir")
    if not session_id or not isinstance(directory, str) or not os.path.isabs(directory):
        return None
    evidence = _card_private_mapping(Path(directory) / "decode.json", limit=4096)
    return decode_rate.dsh(evidence, session_id)


def _card_child_state(directory: Path, name: str, registration: dict) -> dict:
    state = _card_private_mapping(directory / f"{name}.json")
    if (state.get("launch_origin") != "child"
            or os.path.lexists(directory / f".{name}.registration-pending.json")
            or os.path.lexists(directory / f".{name}.legacy-migration.json")):
        return {}
    try:
        _child_resume_module()._validate_identity(
            state, agent_name=name, agent_id=registration["agent_id"],
            project_key=registration["project_key"], program=registration["program"])
        if state.get("tools_change_generation"):
            if not _confirm_late_resume(directory, name, registration, state):
                return {}
            state.pop("tools_change_generation")
    except ValueError:
        return {}
    return state


@functools.lru_cache(maxsize=512)
def _card_local_tmux_value(name, key, candidate, generation, refresh_bucket):
    # tmux formats also see server-global values. A session-local lookup proves
    # positive candidates only and its cache key follows the session generation.
    value = _tmux(["show-environment", "-t", "=" + name, key]).rstrip("\n")
    return candidate if value == f"{key}={candidate}" else ""


def _card_session_env(name, session, key, candidate):
    if not candidate or not _valid(name):
        return ""
    observed = session.get("_display_environment", {})
    if key in observed:
        return candidate if observed[key] == f"{key}={candidate}" else ""
    generation = (session.get("server_pid"), session.get("session_id"), session.get("created"))
    return _card_local_tmux_value(name, key, candidate, generation, int(time.monotonic() // 10))


def _instance_pane_binding(row: dict, session: dict, mail_agent_id: int | None, *, now, claude_index=None,
                           include_decode=False, cache_files=False) -> dict | None:
    """Bind a pane to its canonical registration using the harness's launch evidence."""
    if type(mail_agent_id) is not int:
        return None
    name, program = row["name"], row["program"]
    registration = _resume_registration(name, {program})
    if not registration or registration["agent_id"] != mail_agent_id:
        return None
    codex = program in {"codex", "codex-cli"}
    if codex and not _codex_pane_launch_matches(name, session, registration):
        return None
    if not codex and (type(session.get("created")) is not int or session["created"] <= 0):
        return None
    binding = _history_binding_fields(row, now=now, claude_index=claude_index,
                                      session_state=session, include_activity=row["running"],
                                      include_decode=include_decode and row["running"], cache_files=cache_files)
    # A Codex launch marker identifies the pane even before a transcript is
    # recorded. Other harnesses require their verified receipt for this pane.
    if codex or (binding.get("history_binding") == "bound" and binding.get("history_receipt_ts")):
        return binding
    return None


def _codex_pane_launch_matches(name: str, session: dict, registration: dict) -> bool:
    """Verify the current pane's session-local launch against its registration."""
    marker = session.get("codex_launch_id", "")
    if not isinstance(marker, str) or not re.fullmatch(r"[a-f0-9]{32}", marker):
        return False
    launch = _card_private_mapping(Path(CODEX_LAUNCH_DIR) / f"{registration['agent_id']}.json")
    project_matches = _INSTANCE_SCOPE.project_matches if _INSTANCE_SCOPE is not None else lambda a, b: a == b
    if (launch.get("schema_version") != 1 or launch.get("provider") != "codex"
            or type(launch.get("agent_id")) is not int
            or launch.get("agent_id") != registration["agent_id"] or launch.get("agent_name") != name
            or launch.get("program") != registration["program"] or launch.get("binding_conflicted") is not False
            or not project_matches(launch.get("project_key"), registration["project_key"])
            or launch.get("launch_id") != marker):
        return False
    return bool(_card_session_env(name, session, "AGENTSTACK_CODEX_LAUNCH_ID", marker))


def _instance_app_matches(runtime: dict, agent_id: int, project_key: str) -> bool:
    runtime_id = runtime.get("agent_id")
    return (type(runtime_id) is int and runtime_id == agent_id
            and _INSTANCE_SCOPE.project_matches(runtime.get("project_key"), project_key))


def _card_codex_provenance(row, session, registration):
    expected_at = None
    if session:
        launch = _card_private_mapping(Path(CODEX_LAUNCH_DIR) / f"{registration['agent_id']}.json")
        live_id = _card_session_env(row["name"], session, "AGENTSTACK_CODEX_LAUNCH_ID",
                                    session.get("codex_launch_id"))
        expected_at = launch.get("expected_at")
        if live_id:
            if live_id != launch.get("launch_id"):
                return {}
        elif (type(expected_at) not in (int, float)
              or not session.get("created") or not session["created"] <= expected_at <= time.time()):
            return {}
    provenance, error = _codex_resume_provenance(
        row["name"], registration=registration, transcript_path=row["transcript_path"])
    return {**provenance, "expected_at": expected_at} if provenance and not error else {}


def _codex_saved_permission_tools(directory, name, state):
    spec = _child_tools_module().read_codex_record(str(directory / f"{name}.tools.json"))
    if spec is not None:
        return spec
    # A generated child with an unmodified selection deliberately has no
    # tools file. Its retained MCP profile records the launcher default.
    base = {"inherit": "default", "orrery-only": "mail-only"}.get(state.get("codex_mcp_profile"))
    return {"base": base, "tools": {}} if base else None


_CLAUDE_DEFAULT_LAUNCH = "permission-default-"


def _claude_live_default_tools(live, state):
    # Earlier default launches deliberately omitted the private tools record.
    # A measured live tmux launch without an allocated marker proves that
    # case. A present marker with missing file is damaged launch evidence.
    if not live or not state or not re.fullmatch(r"\$\d+", live.get("session_id", "")):
        return None
    key = "AGENTSTACK_CLAUDE_LAUNCH_ID"
    observed = _tmux_run(["show-environment", "-t", live["session_id"], key],
                         capture_output=True, text=True, timeout=2)
    empty = (observed.returncode == 0 and observed.stdout.strip() in (key + "=", "-" + key)
             or observed.returncode == 1 and observed.stderr.strip() == f"unknown variable: {key}")
    if not empty:
        return None
    return {"base": "default", "tools": {}, "standalone": not state.get("parent_agent"),
            "claude_chrome": False, "chrome_device": "", "launch_id": _CLAUDE_DEFAULT_LAUNCH}


def _card_screen_launches():
    """Read the screen gate's current permissions once per roster."""
    try:
        screen = _screen_http().state_module(HOOKS_DIR)
        store = screen.Store(RUNTIME_DIR)
        runtime = screen.launch_runtime(RUNTIME_DIR)
        launches = store.list()
    except (OSError, ValueError, sqlite3.Error):
        return {}
    return {
        launch["agent"]: {**launch, "binding_file": str(screen.binding_path(
            store, {key: launch[key] for key in screen.TARGET}))}
        for launch in launches if launch["runtime"] == runtime
    }


def _card_claude_screen_mode(screen_launch, definition, project):
    env = definition.get("env") if isinstance(definition, dict) else None
    if (screen_launch and screen_launch["project"] == project and isinstance(env, dict)
            and env.get("AGENTSTACK_SCREEN_BINDING_FILE") == screen_launch["binding_file"]):
        return screen_launch["computer_use"]
    return None


def _card_process_permissions(session, process_tree, program, kind):
    @functools.cache
    def read(pid):
        return agent_process.argv(pid)

    pid = _agent_process_pid(
        session.get("pane_pid"), process_tree, program,
        match=lambda pid, _name, _program: agent_process.matches_harness(read(pid), kind),
    )
    return agent_process.observe(pid, process_tree, kind, read=read)


def _card_antigravity_permissions(plan, screen_launch, project, identity, *, selection=None):
    supplied = plan.get("tools")
    tools = _child_tools_module()
    try:
        spec = selection
        if spec is None and isinstance(supplied, list) and all(isinstance(arg, str) for arg in supplied):
            spec = tools.normalize(tools=tools.parse_cli(supplied), platform="darwin")
        if spec is not None:
            tools.check_provider(spec, "gemini")
    except tools.ToolsError:
        spec = None
    if spec is None:
        return agent_card.antigravity_tool_permissions(None)
    if plan.get("standalone") is False and "browser_mode" not in spec["tools"]:
        spec = {**spec, "tools": {**spec["tools"], "browser_mode": "off"}}
    browser_mode = spec["tools"].get("browser_mode")
    if (screen_launch and plan.get("screen_tmux") == identity
            and screen_launch["project"] == project
            and screen_launch["generation"] == plan.get("screen_generation")):
        return {**agent_card.antigravity_tool_permissions(spec, screen_launch["computer_use"], screen_live=True),
                "browser_mode": browser_mode}
    mode = plan.get("screen_launch_mode")
    if mode not in ("off", "view", "control"):
        mode = tools.screen_mode(spec) or "off"
    return {**agent_card.antigravity_tool_permissions(spec, mode), "browser_mode": browser_mode}


def _session_context_fields(row, session, registration, provenance, *, include_observed_at=False):
    """Overlay provider data on the pane fields after live-history verification."""
    if (row.get("running") is not True or not session or not registration
            or row.get("history_binding") != "bound" or row.get("reader_phase") == "compacting"):
        return {}
    sid, transcript = row.get("history_session_id"), row.get("transcript_path")
    program, created = row.get("program"), session.get("created")
    if program in ("claude", "claude-code"):
        if include_observed_at:
            return context_observation.claude_context(RUNTIME_DIR, sid, transcript, created, include_observed_at=True)
        return context_observation.claude_context(RUNTIME_DIR, sid, transcript, created)
    if program in _CODEX_PROGRAMS and provenance:
        expected_at = provenance.get("expected_at")
        now = time.time()
        if (type(expected_at) in (int, float) and 0 < expected_at <= now
                and type(created) in (int, float) and 0 < created <= now):
            # Resume can temporarily retain the preceding history receipt.
            if include_observed_at:
                return context_observation.codex_context(sid, transcript, max(created, expected_at), include_observed_at=True)
            return context_observation.codex_context(sid, transcript, max(created, expected_at))
    return {}


def _agent_card_fields(row, session, runtime, registration, codex_catalog, *, screen_launch=None, process_tree=None,
                       rotation_evidence=None, include_decode=True, include_codex_cwd=True):
    native_servers_known = False
    name, program = row["name"], row.get("program")
    channels = (program in {"claude", "claude-code"}
                and _uses_claude_channels(session.get("pane_pid"), process_tree))
    resident_reason = _permission_resident_reason(
        name, persistent=row.get("lifecycle") == "persistent", channels=channels)
    if program == "antigravity" and registration and _valid(name):
        children = Path(RUNTIME_DIR) / "child-agents"
        state = _card_child_state(children, name, registration)
        plan = state.get("gemini_launch")
        if isinstance(plan, dict):
            identity = f'{name}|{session.get("session_id")}|{session.get("created")}|{session.get("tmux_pid")}'
            status = _card_private_mapping(children / f"{name}.agy-status.json") if row.get("running") else {}
            if status.get("tmux") != identity:
                status = {}
            selection = None
            reason = _PERMISSION_HISTORY_UNVERIFIED
            if row.get("history_binding") == "bound" and row.get("history_session_id"):
                try:
                    helper = _gemini_interactive_module(str(Path(HOOKS_DIR) / "gemini_interactive.py"))
                    helper["launch_parent"](state)
                    cwd = helper["validate_plan"](plan)
                    if not helper["uses_launch_config"](plan):
                        helper["_workspace_mcp_snapshot"](Path(RUNTIME_DIR), state, cwd)
                    changed = helper["permission_selection"](Path(RUNTIME_DIR), state, row["history_session_id"])
                    selection = changed["selection"] if changed else None
                    reason = ""
                except (OSError, RuntimeError, ValueError, KeyError):
                    reason = "Antigravity's saved launch settings are unavailable"
            reason = resident_reason or reason
            size = status.get("ctx_window_tokens")
            size = size if type(size) is int and size > 0 else None
            used = status.get("ctx_used")
            used = used if size is not None and type(used) is int and 0 <= used <= 100 else None
            levels = _live_effort_levels("antigravity", plan.get("model") or status.get("model_id"))
            return {"cwd": agent_card.absolute_cwd(plan.get("cwd")),
                    "model_id": agent_card.native_model_id(status.get("model_id")) or plan.get("model"),
                    "effort": status.get("effort") or plan.get("effort"),
                    "efforts": levels,
                    "effort_live": bool(levels and row.get("running") is True),
                    "act_state": status.get("activity"),
                    "parent_state": "top" if plan.get("standalone") is True else "child",
                    "parent_agent": state.get("parent_agent"),
                    "permission_resume_supported": not reason, "permission_resume_reason": reason,
                    "harness_kind": "antigravity", **_card_antigravity_permissions(
                        plan, screen_launch if row.get("running") else None, registration["project_key"], identity,
                        selection=selection),
                    "ctx_window": str(size) if size is not None else None,
                    "ctx_window_tokens": size, "ctx_used": used}
    kind = agent_card.HARNESS_KIND.get(program)
    cwd = agent_card.absolute_cwd(session.get("cwd")) if kind else None
    candidate_parent = agent_card.parent_name(session.get("parent_agent"), name) if kind else None
    parent = _card_session_env(name, session, "PARENT_AGENT", candidate_parent) or None
    live_parent = parent
    parent_state = "child" if parent else "top" if row.get("parentless") is True else None
    model = effort = computer = browser = spec = None
    managed_screen = adoption = False
    effort_extra = {}
    if kind in harness_runtime.HARNESSES and row.get("running") is True:
        effort_extra["effort_unavailable"] = "unreported"
    decode = None
    provenance = {}
    state = {}
    permission_reason = (_PERMISSION_SETTINGS_MISSING if kind in {"claude", "codex", "antigravity", *harness_runtime.HARNESSES}
                         else _PERMISSION_UNSUPPORTED)
    if kind == "codex":
        model = agent_card.codex_model_id(runtime.get("codex_card_model"), codex_catalog)
        effort = runtime.get("codex_card_effort")
    elif kind == "dsh":
        effort = runtime.get("dsh_card_effort")

    transcript = row.get("transcript_path") if row.get("history_binding") == "bound" else None
    children = Path(RUNTIME_DIR) / "child-agents"
    if registration and kind and _valid(name):
        state = _card_child_state(children, name, registration)
    if registration and transcript and _valid(name):
        state_parent = agent_card.parent_name(state.get("parent_agent"), name)
        servers = {}
        chrome = isolated = False
        codex_browser_off = False
        if kind == "claude":
            sid = row.get("history_session_id")
            model, effort, last_cwd = agent_card.claude_turn(transcript, sid)
            if include_decode:
                decode = _decode_for(kind, transcript, sid)
            cwd = cwd or last_cwd
            launch = None
            if sid:
                try:
                    launch = _claude_chrome_policy_module().session_record(
                        str(children), name, _claude_launch_sid(name, sid, transcript))
                except (OSError, ValueError, RuntimeError):
                    pass
            if launch is None and row.get("running"):
                try:
                    launch = _claude_live_default_tools(session, state)
                except (OSError, RuntimeError, subprocess.SubprocessError):
                    pass
            if launch:
                if state:
                    permission_reason = ("The agent's parent changed"
                                         if (parent and parent != state_parent)
                                         or (launch["standalone"] and state_parent) else "")
                if not parent:
                    parent_state = "top" if launch["standalone"] else "child"
                    if parent_state == "child":
                        parent = state_parent
                spec = launch
                chrome = launch["claude_chrome"]
                isolated = launch["base"] == "mail-only"
                # An unrelated or replaced definition does not represent this launch.
                selected = {"cua-driver", "chrome-devtools", "orrery-screen"}.intersection(
                    launch["tools"].get("mcp", ()))
                if launch["tools"].get("screen", {}).get("server") == "orrery-screen":
                    selected.add("orrery-screen")
                managed_screen = "orrery-screen" in selected
                if selected:
                    saved = _card_private_mapping(children / f"{name}.mcp.json").get("mcpServers")
                    if isinstance(saved, dict):
                        servers = {key: saved[key] for key in selected if key in saved}
            elif state_parent and not session:
                parent, parent_state = state_parent, "child"
        elif kind == "codex":
            provenance = _card_codex_provenance(row, session, registration)
            if include_decode:
                decode = _decode_for(kind, transcript, row.get("history_session_id"))
            if include_codex_cwd and not cwd and (provenance or not session):
                cwd = agent_card.absolute_cwd(_codex_meta(transcript, cache_files=True)[1])
            origin = provenance.get("launch_origin")
            if origin == "standalone" and not parent:
                parent_state = "top"
            if origin == "child" and state:
                if not parent and state.get("codex_standalone") is True:
                    parent_state = "top"
                elif not parent and state_parent:
                    parent, parent_state = state_parent, "child"
                try:
                    spec = _codex_saved_permission_tools(children, name, state)
                except (OSError, ValueError, RuntimeError):
                    pass
                if spec is not None:
                    permission_reason = ("The agent's parent changed"
                                         if (parent and parent != state_parent)
                                         or (state.get("codex_standalone") and state_parent) else "")
                settings = _card_private_mapping(children / f"{name}.codex-home" / "config.toml")
                servers = settings.get("mcp_servers", {})
                isolated = bool(spec and spec["base"] == "mail-only" and settings)
                if (spec and settings and isinstance(servers, dict)
                        and not spec["tools"].get("chrome_extension")):
                    tools_module = _child_tools_module()
                    codex_browser_off = not any(
                        isinstance(definition, dict) and definition.get("enabled") is not False
                        and tools_module._codex_chrome_server(key, definition)
                        for key, definition in servers.items()
                    )
        elif kind in harness_runtime.HARNESSES and state:
            try:
                resume = _child_resume_module()
                launch = resume.native_resume_input(Path(RUNTIME_DIR), state)
            except (OSError, ValueError, TypeError):
                launch = {}
            if launch.get("resume_session_id") == row.get("history_session_id") and launch:
                cwd = cwd or agent_card.absolute_cwd(launch.get("cwd"))
                model = agent_card.native_model_id(launch.get("model") or registration.get("model"))
                effort, effort_extra = _native_effort_card(launch, state, effort, row.get("running"))
                if hasattr(resume, "native_approval") and not state.get("tools_change_generation"):
                    effort_extra["approval_mode"] = resume.native_approval(launch)
                if kind == "dsh":
                    decode = _decode_dsh(state, row.get("history_session_id"))
                try:
                    selection = resume.native_tools_selection(Path(RUNTIME_DIR), state, launch)
                    spec = _child_tools_module().normalize(selection.get("base"), selection.get("tools"))
                except (OSError, ValueError, TypeError):
                    launch = {}
            if launch.get("resume_session_id") == row.get("history_session_id") and launch:
                if launch.get("parent_agent", state_parent) == state_parent and (not parent or parent == state_parent):
                    parent = state_parent
                    parent_state = "child" if parent else "top"
                    permission_reason = ""
                else:
                    permission_reason = "The agent's parent changed"
                plan = launch.get("mcp_selection")
                if isinstance(plan, dict):
                    servers = plan.get("servers", {})
                    isolated = plan.get("inherit") is False and bool(spec and spec["base"] == "mail-only")
                    managed_screen = _child_tools_module().screen_mode(spec) is not None
                    native_servers_known = isinstance(servers, dict) and "servers" in plan
            else:
                spec = None
        computer, browser = agent_card.tool_permissions(
            spec, servers if isinstance(servers, dict) else {}, chrome=chrome, isolated=isolated,
            native_servers_known=native_servers_known)
        if browser is None and codex_browser_off:
            browser = False
        if kind == "claude" and spec and spec.get("browser_disabled"):
            browser = False
        if managed_screen and row.get("running"):
            computer = _card_claude_screen_mode(
                screen_launch, servers.get("orrery-screen"), registration["project_key"])

    if kind in {"claude", "codex", "antigravity"} and row.get("running") is True:
        levels = _live_effort_levels(kind, model or row.get("model"))
        if levels:
            effort_extra.update({"efforts": list(levels), "effort_live": True})
    if (row.get("running") and kind in (None, "claude") and session.get("mail_disabled") == "1"
            and session.get("mail_disabled_reason") in _CLAUDE_MAIL_UNAVAILABLE):
        marker = session.get("claude_conversation_tools", "")
        match = re.fullmatch(r"([01]):([0-9a-f]{32})?", marker)
        if match and _card_session_env(name, session, _CLAUDE_CONVERSATION_TOOLS_ENV, marker):
            chrome_flag, generation = match.groups()
            browser = chrome_flag == "1"
            computer = "off" if generation is None else (
                screen_launch["computer_use"] if screen_launch and screen_launch["generation"] == generation else None)
        elif kind == "claude" and _card_session_env(name, session, "AGENTSTACK_MAIL_DISABLED", "1"):
            # An older conversation-only launch has no evidence for its tools.
            computer = browser = None

    observed = agent_card.antigravity_tool_permissions(None) if kind == "antigravity" else {}
    if spec is not None:
        selected = spec["tools"]
        if kind == "hermes" and launch.get("hermes_permission") in ("workspace-write", "danger-full-access"):
            observed["_hermes_permission"] = launch["hermes_permission"]
        if computer is not None:
            observed["computer_use_source"] = "relay" if managed_screen and row.get("running") else "launch"
        if browser is not None:
            observed["browser_use_source"] = "launch"
        if "browser_mode" in selected:
            observed["browser_mode"] = selected["browser_mode"]
        elif kind == "claude" and chrome:
            observed["browser_mode"] = "personal"
        if selected.get("chrome_extension"):
            observed["browser_change_reason"] = "Disable the separately configured Chrome extension before changing Browser use"
    if (permission_reason == _PERMISSION_SETTINGS_MISSING and computer is None and browser is None
            and row.get("running") is True and session.get("mail_disabled") != "1"):
        observed = _card_process_permissions(session, process_tree, program, kind)

    if state.get("spawn_tools") and session.get("mail_disabled") != "1":
        launch = agent_card.launch_tool_permissions(state["spawn_tools"])
        current = {"computer_use": computer, "browser_use": browser, **observed}
        for key in ("computer_use", "browser_use"):
            if key == "computer_use" and managed_screen and row.get("running"):
                continue
            if current.get(key) is None and launch[key] is not None:
                observed.pop(f"{key}_reason", None)
                observed.update({key: launch[key], f"{key}_source": "launch"})
                if key == "browser_use" and launch["browser_mode"] is not None:
                    observed["browser_mode"] = launch["browser_mode"]

    if (kind in {"claude", "codex", "antigravity"} and registration and transcript and not parent
            and not os.path.lexists(Path(RUNTIME_DIR) / "child-agents" / f"{name}.json")
            and (kind != "codex" or provenance.get("launch_origin") == "standalone")
            and (kind != "antigravity" or sys.platform in {"darwin", "linux"})
            and (kind != "claude" or spec is None or spec.get("standalone") is True)):
        parent_state = "top"
        permission_reason = _standalone_permission_block(registration, name)
        adoption = not permission_reason
    if resident_reason:
        permission_reason = resident_reason
    elif row.get("surface") == "codex-app" or program == "codex-app":
        permission_reason = "Codex App does not support changing permissions on resume"
    elif session.get("mail_disabled") == "1":
        permission_reason = "Conversation-only resume has no saved permissions"

    checkpoint = (rotation_evidence.checkpoint(row, registration, state, live_parent, resident_reason, kind, provenance)
                  if rotation_evidence is not None else None)
    if checkpoint is not None and not _card_session_env(name, session, "AGENTSTACK_RESERVED_IDENTITY", "1"):
        checkpoint = None
    if checkpoint is not None and kind == "codex":
        marker = session.get("codex_launch_id", "")
        if not (isinstance(marker, str) and re.fullmatch(r"[0-9a-f]{32}", marker)
                and _card_session_env(name, session, "AGENTSTACK_CODEX_LAUNCH_ID", marker)):
            checkpoint = None
    if checkpoint is None:
        context_fields = _session_context_fields(row, session, registration, provenance)
    else:
        context_fields = _session_context_fields(row, session, registration, provenance, include_observed_at=True)
        rotation_evidence.record(row, registration, live_parent, kind, checkpoint, context_fields)
    return {
        **({"permission_resume_supported": not permission_reason, "permission_resume_reason": permission_reason}
           if permission_reason != _PERMISSION_UNSUPPORTED else {}),
        **({"permission_managed_launch": True} if adoption and not permission_reason else {}),
        "cwd": cwd, "model_id": model, "effort": effort, "harness_kind": kind, **effort_extra,
        **_decode_card(decode, running=row.get("running")),
        "ctx_window_tokens": harness_context.window_tokens(row.get("ctx_window")) if kind else None,
        **context_fields,
        **({"ctx_used": None, "ctx_window": None, "ctx_window_tokens": None} if kind == "antigravity" else {}),
        "computer_use": computer, "browser_use": browser, **observed,
        "parent_state": parent_state, "parent_agent": parent,
    }


_CUA_MISSING_REASON = ("cua-driver is not defined; add it to ~/.claude.json "
                       "or choose Off (docs/computer-use.md)")
_CLAUDE_SETTINGS_CACHE = _VersionedDisplayCache(8)


def _claude_settings(path=None):
    """One parse per ~/.claude.json version, shared by every roster build."""
    path = path or _env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json")
    try:
        return _CLAUDE_SETTINGS_CACHE.get(
            path, lambda: _file_target_version(path),
            lambda: _child_tools_module()._load_claude_settings(path))
    except Exception:
        return None  # An unreadable file is different from a missing file ({}).


def _claude_mcp_version(settings):
    """Only MCP definitions feed claude_plan. Empty project entries also
    matter because they shadow a realpath alias in _project_entry."""
    if settings is None:
        return None
    projects = settings.get("projects")
    scoped = {k: v.get("mcpServers") for k, v in projects.items()
              if isinstance(v, dict)} if isinstance(projects, dict) else {}
    return hashlib.sha256(json.dumps(
        [settings.get("mcpServers"), scoped], sort_keys=True).encode()).digest()


@functools.lru_cache(maxsize=128)
def _cua_definition_reason(claude_json: str, config_version, cwd: str, physical_cwd: str) -> str | None:
    """One read/parse per ~/.claude.json version, not per roster row."""
    try:
        module = _child_tools_module()
        settings = module._load_claude_settings(claude_json)
        module._copyable_definition("cua-driver", settings, cwd)
    except Exception:
        return _CUA_MISSING_REASON
    return None


def _computer_use_unavailable(row: dict, *, definition_reason=None) -> dict | None:
    """Why a direct Cua Driver choice cannot be offered for this child."""
    if (row.get("harness_kind") != "claude" or sys.platform == "darwin"
            or row.get("computer_use_source") == "relay"):
        return None
    cwd = row.get("cwd")
    if not isinstance(cwd, str) or not cwd:
        return None
    if definition_reason is not None:
        reason = definition_reason(cwd)
        return {mode: {"reason": reason} for mode in ("view", "control")} if reason else None
    path = _env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json")
    reason = _cua_definition_reason(path, _file_target_version(path), cwd, os.path.realpath(cwd))
    return {mode: {"reason": reason} for mode in ("view", "control")} if reason else None


def _file_target_version(path):
    """Version a file read through its path, including a symlink's target."""
    if not path:
        return None
    version = file_version(path)
    if version is not None and stat.S_ISLNK(version[5]):
        return version, file_version(path, follow_symlinks=True)
    return version


class _PollFsCache:
    """Per-poll memo of stat/realpath lookups shared across stopped rows."""

    def __init__(self):
        self._versions = {}
        self._targets = {}
        self._realpaths = {}
        self._isdirs = {}

    def file_version(self, path, *, follow_symlinks=False):
        if not path:
            return None
        key = (path, follow_symlinks)
        if key not in self._versions:
            self._versions[key] = file_version(path, follow_symlinks=follow_symlinks)
        return self._versions[key]

    def target_version(self, path):
        if not path:
            return None
        if path not in self._targets:
            version = self.file_version(path)
            if version is not None and stat.S_ISLNK(version[5]):
                self._targets[path] = (version, self.file_version(path, follow_symlinks=True))
            else:
                self._targets[path] = version
        return self._targets[path]

    def directory_identity(self, path):
        version = self.file_version(path)
        return (version[:2], version[5:]) if version is not None else None

    def realpath(self, path):
        if path not in self._realpaths:
            self._realpaths[path] = os.path.realpath(path)
        return self._realpaths[path]

    def lexists(self, path):
        return self.file_version(path) is not None

    def isdir(self, path):
        if path not in self._isdirs:
            self._isdirs[path] = os.path.isdir(path)
        return self._isdirs[path]

    def version_reader(self, cached, fresh):
        """Use the poll memo for the lookup, then re-stat fresh on a miss."""
        first = True

        def read():
            nonlocal first
            if first:
                first = False
                return cached()
            return fresh()

        return read


@dataclass(frozen=True)
class _RetainedDisplayState:
    native_dir: str | None = None
    gemini_cwd: str | None = None
    gemini_binary: str | None = None
    gemini_python: str | None = None
    expires_at: float | None = None
    legacy_claude: bool = False
    gemini_legacy_workspace: bool = False


def _display_private_json(path, label, limit):
    try:
        record = json.loads(_read_private_regular(path, label, limit))
    except (OSError, ValueError, RecursionError):
        return {}
    return record if isinstance(record, dict) else {}


def _retained_display_state(path, *, fs=None):
    """Only the paths and deadlines needed to version stopped-row reads."""
    def read():
        state = _display_private_json(path, "Retained child state", 65536)
        plan = state.get("gemini_launch")
        plan = plan if isinstance(plan, dict) else {}
        try:
            expiry = datetime.fromisoformat(state["resume_expires_at"])
            expiry = expiry.timestamp() if expiry.tzinfo else None
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            expiry = None

        def string(value):
            if not isinstance(value, str) or "\0" in value:
                return None
            try:
                os.fsencode(value)
            except UnicodeError:
                return None
            return value

        directory = string(state.get("harness_state_dir"))
        return _RetainedDisplayState(
            native_dir=os.fspath(Path(directory)) if directory else None,
            gemini_cwd=string(plan.get("cwd")),
            gemini_binary=string(plan.get("binary")),
            gemini_python=string(plan.get("python")),
            expires_at=expiry,
            legacy_claude=set(state) == {"agent_name", "project_key", "registration_token"},
            gemini_legacy_workspace=bool(plan) and plan.get("standalone") is not True
            and plan.get("worktree") is not False and plan.get("workspace_mcp_hashes") is None,
        )

    version = (fs.version_reader(lambda: fs.file_version(path), lambda: file_version(path))
               if fs is not None else lambda: file_version(path))
    return _ROSTER_HISTORY_FILES.get(("retained-display-state", path), version, read)


def _native_display_inputs(directory, *, fs=None):
    def read():
        source = _card_private_mapping(Path(directory) / "input.json")
        applied = _effort_record({"harness_state_dir": directory}, "effort-applied.json")
        _, applied_ok = _effort_value(applied)
        applied_at = _effort_timestamp(applied.get("at")) if applied_ok else None
        decode = _card_private_mapping(Path(directory) / "decode.json", limit=4096)
        return source.get("cwd"), applied_at, decode.get("at")

    def version(fv):
        return tuple(fv(os.path.join(directory, name))
                     for name in ("input.json", "effort-applied.json", "decode.json"))

    reader = (fs.version_reader(lambda: version(fs.file_version), lambda: version(file_version))
              if fs is not None else lambda: version(file_version))
    return _ROSTER_HISTORY_FILES.get(("native-display-inputs", directory), reader, read)


def _saved_browser_mode(path, *, fs=None):
    def read():
        record = _display_private_json(path, "Saved tools", 65536)
        tools = record.get("tools")
        mode = tools.get("browser_mode") if isinstance(tools, dict) else None
        return mode if isinstance(mode, str) else ""

    version = (fs.version_reader(lambda: fs.file_version(path), lambda: file_version(path))
               if fs is not None else lambda: file_version(path))
    return _ROSTER_HISTORY_FILES.get(("saved-browser-mode", path), version, read)


class _FinishedRosterRow:
    """Version the files used by display cards and resume preflight.

    Each roster validates provider history and runtime ownership. Cached
    enrichment takes the current binding verdict as an input.
    """

    def __init__(self, row, registration, scope, config, physical_children, *, fs=None):
        self.name = name = row["name"]
        self.kind = agent_card.HARNESS_KIND.get(row.get("program"))
        self.children = children = os.path.join(RUNTIME_DIR, "child-agents")
        self.physical_children = physical_children
        self.fs = fs
        self.state = os.path.join(children, f"{name}.json")
        self.token = os.path.join(RUNTIME_DIR, f"agent_token_{name}")
        self.tombstone = os.path.join(RUNTIME_DIR, "child-resume-tombstones", f"{registration['agent_id']}.json")
        self.tools = os.path.join(children, f"{name}.tools.json")
        self.home = os.path.join(children, f"{name}.codex-home")
        self.sid = row.get("history_session_id")
        self.transcript = row.get("transcript_path") if row.get("history_binding") == "bound" else None
        self.index = os.path.join(SESSION_INDEX_DIR, f"{registration['agent_id']}.json")
        self.codex_launch = os.path.join(CODEX_LAUNCH_DIR, f"{registration['agent_id']}.json")
        self.pending = tuple(os.path.join(children, f".{name}.{suffix}.json")
                             for suffix in ("registration-pending", "legacy-migration"))
        self.key = (*scope, name, tuple(registration.items()), config,
                    *(row.get(field) for field in ("category", "surface", "parentless", "standalone",
                                                   "lifecycle", "ctx_window", "history_binding",
                                                   "history_binding_reason_code", "history_session_id", "transcript_path")))

    def _claude_launch(self, session_id):
        return os.path.join(self.children, f"{self.name}.claude-launch.{session_id}.json")

    def _permission_files(self, *, fs=None):
        fv = fs.file_version if fs is not None else file_version
        return (fv(self.state), *map(fv, self.pending),
                fv(self.token), fv(self.tombstone))

    @functools.cached_property
    def _observed_permission_files(self):
        return self._permission_files(fs=self.fs)

    def version_reader(self, version, *args):
        # Card and resume cache lookups start from one observation per row.
        # A cache miss reads the files again before publishing its result.
        observed = True

        def read():
            nonlocal observed
            if observed:
                observed = False
                return version(*args, read_permissions=lambda: self._observed_permission_files, fs=self.fs)
            return version(*args, read_permissions=self._permission_files, fs=None)

        return read

    def _retained_state(self, version, *, fs=None):
        return _retained_display_state(self.state, fs=fs) if version is not None else _RetainedDisplayState()

    def _native_version(self, directory, *, card, fs=None):
        owned = os.path.join(self.physical_children, self.name + ".harness")
        if not directory or (directory != owned and os.path.dirname(directory) != owned):
            return ()
        fv = fs.file_version if fs is not None else file_version
        ftv = fs.target_version if fs is not None else _file_target_version
        di = fs.directory_identity if fs is not None else directory_identity
        cwd, applied, decode = _native_display_inputs(directory, fs=fs)
        now = time.time()
        files = ("input.json", "native-session.json")
        if card:
            files += ("effort-applied.json", "effort-pending.json", "effort-capability.json", "decode.json")
        return (directory, di(owned), di(directory),
                ftv(cwd if isinstance(cwd, str) else None),
                *(fv(os.path.join(directory, file)) for file in files),
                card and applied is not None and now - applied < 300,
                card and decode_rate.is_fresh(decode, now))

    def _gemini_version(self, state, *, fs=None):
        fv = fs.file_version if fs is not None else file_version
        ftv = fs.target_version if fs is not None else _file_target_version
        di = fs.directory_identity if fs is not None else directory_identity
        rp = fs.realpath if fs is not None else os.path.realpath
        cwd = state.gemini_cwd
        workspace = ()
        if cwd and os.path.isabs(cwd):
            agents = os.path.join(cwd, ".agents")
            workspace = (rp(cwd), di(cwd), di(agents),
                         fv(os.path.join(agents, "hooks.json")),
                         ftv(os.path.join(agents, "mcp_config.json")))
        return (workspace, *(ftv(path) for path in (state.gemini_binary, state.gemini_python)))

    def card_is_dynamic(self):
        # Older workspaces without a saved config hash reconstruct an expected
        # MCP configuration using the current browser and screen transports.
        return (self.kind == "antigravity" and bool(self.transcript)
                and self._retained_state(self._observed_permission_files[0], fs=self.fs).gemini_legacy_workspace)

    def card_version(self, *, read_permissions, fs=None):
        kind = self.kind
        if kind is None:
            return ()
        if kind != "antigravity" and not self.transcript:
            return read_permissions()
        fv = fs.file_version if fs is not None else file_version
        ftv = fs.target_version if fs is not None else _file_target_version
        di = fs.directory_identity if fs is not None else directory_identity
        common = read_permissions()
        state = common[0]
        if kind == "antigravity":
            return (*common, fv(self.tools), self._gemini_version(self._retained_state(state, fs=fs), fs=fs))
        if kind == "claude":
            launch_sid = _claude_launch_sid(self.name, self.sid, self.transcript)
            files = (self._claude_launch(launch_sid), os.path.join(self.children, f"{self.name}.mcp.json"))
            versions = (ftv(self.index), *map(fv, files))
        elif kind == "codex":
            versions = (fv(self.index), di(self.home),
                        fv(os.path.join(self.home, "config.toml")), fv(self.tools))
        else:
            directory = self._retained_state(state, fs=fs).native_dir
            versions = (fv(self.tools), self._native_version(directory, card=True, fs=fs))
        return (*common, ftv(self.transcript), *versions)

    def resume_version(self, forecast_path, launch_path, *, read_permissions, fs=None):
        kind = self.kind
        fv = fs.file_version if fs is not None else file_version
        ftv = fs.target_version if fs is not None else _file_target_version
        rp = fs.realpath if fs is not None else os.path.realpath
        if kind is None:
            # Unsupported providers still check for incomplete legacy state.
            return (fv(self.state),)
        if kind == "codex" and not self.transcript:
            return (fv(self.state), ftv(self.codex_launch),
                    ftv(self.index))
        permissions = read_permissions()
        retained = self._retained_state(permissions[0], fs=fs)
        expiry = retained.expires_at
        common = (*permissions, fv(os.path.join(self.children, f".{self.name}.resume.lock")),
                  fv(os.path.join(self.children, f".{self.name}.tools-change.json")),
                  expiry is not None and time.time() >= expiry)
        if kind == "claude":
            return (*common, ftv(forecast_path), fv(launch_path) if launch_path else None,
                    fv(os.path.join(self.children, f"{self.name}.mcp.json")))
        if kind == "codex":
            return (*common, ftv(self.transcript), fv(self.index),
                    ftv(self.codex_launch), rp(self.home), fv(self.tools))
        if kind == "antigravity":
            return (*common, fv(self.tools), self._gemini_version(retained, fs=fs))
        return (*common, fv(self.tools), self._native_version(retained.native_dir, card=False, fs=fs))

    def forecast_launch(self, path):
        if path and path.endswith(".jsonl"):
            sid = os.path.basename(path)[:-6]
            if re.fullmatch(r"[0-9A-Fa-f-]{8,}", sid):
                return self._claude_launch(_claude_launch_sid(self.name, sid, path))
        return None

    def forecast_is_dynamic(self, launch_path):
        le = self.fs.lexists if self.fs is not None else os.path.lexists
        if self.kind == "claude":
            # Legacy ownership and post-expiry recovery query current Mail
            # data. A recorded tools plan may probe the current browser stack.
            state, _, _, _, tombstone = self._observed_permission_files
            if tombstone is not None:
                return True
            if self._retained_state(state, fs=self.fs).legacy_claude:
                return True
            return bool(launch_path and le(launch_path)
                        and _saved_browser_mode(launch_path, fs=self.fs) in {"temporary", "ego"})
        if self.kind == "codex":
            # A Codex tools plan may discover npx or Chrome at preflight time.
            return bool(le(self.tools) and _saved_browser_mode(self.tools, fs=self.fs) in {"temporary", "personal"})
        if self.kind == "antigravity":
            # A changed launch plan can require a fresh relay/browser check.
            return le(self.tools)
        return False


_PERMISSION_CONTROL_FIELDS = (
    "computer_use", "browser_use", "harness_kind", "surface", "lifecycle", "mail_status",
    "running", "category", "permission_managed_launch", "parent_state", "parentless", "standalone",
    "permission_resume_reason", "permission_resume_supported", "history_binding", "history_session_id",
    "resume_capability", "computer_use_source", "browser_use_source", "permission_source",
    "computer_use_reason", "browser_use_reason", "browser_mode", "browser_change_reason", "approval_mode",
)


def _stalled_turn_fields(row: dict, now: float) -> dict:
    """Mark a turn that ended abnormally and was not followed by a new instruction.

    Only a running child at its prompt is considered: a finished child is not
    marked.  A bound transcript is required, and the newest *received* Mail is
    the only "restarted afterwards" evidence.  A send is deliberately not used:
    the dashboard sends this notice as the child, so a send cannot prove that
    the child moved.  Missing evidence stays unknown.

    Before its first response dsh shows no context usage, so its idle screen
    reads as None.  Its record is enough there: dsh writes turn/end only after
    the last retry, never while it is starting, loading or retrying.
    """
    activity = row.get("act_state")
    unread_dsh = activity is None and row.get("program") == "dsh"
    if (activity != "wait" and not unread_dsh) or row.get("running") is not True:
        return {}
    if row.get("history_binding") != "bound":
        return {}
    path = row.get("transcript_path")
    if not isinstance(path, str) or not path:
        return {}
    outcome = turn_outcome.observe(
        row.get("program"), path, session_id=row.get("history_session_id"), now=now)
    if not outcome or outcome.get("state") != "stalled":
        return {}
    at = outcome.get("at")
    created = row.get("created")
    if at is None or now - at > turn_outcome.STALLED_MAX_AGE:
        return {}
    if type(created) in (int, float) and created and at < created - 5:
        return {}
    instruction = row.get("instruction")
    instructed = instruction.get("ts") if isinstance(instruction, dict) else None
    if type(instructed) in (int, float) and instructed > at:
        return {}
    code = outcome.get("reason") or "unknown"
    fields = {"act_state": "stalled",
              "stall_reason": turn_outcome.REASONS.get(code, "the last turn did not finish"),
              "stall_reason_code": code, "stall_at": at}
    reset = outcome.get("reset")
    if isinstance(reset, str) and reset:
        fields["stall_reset"] = reset
    return fields


def _add_open_stickers(rows: list[dict]) -> None:
    """Put each agent's unanswered stickers on its row. None is unreadable, never zero."""
    key, column = (("name", "sender_name") if _INSTANCE_SCOPE is None else ("mail_agent_id", "sender_id"))
    try:
        with _db() as con:
            found = mobile_stickers.waiting(con, column)
    except sqlite3.Error:
        found = None
    for row in rows:
        owner = row.get(key)
        if found and owner in found:
            row["open_stickers"] = found[owner]
        elif row["running"]:
            row["open_stickers"] = None if found is None or owner is None else {"count": 0, "since": None}


@_with_registration_batch
def build_agents(history_days: float | None = HISTORY_DAYS_DEFAULT, *, defer_history: bool = False,
                 rotation_evidence=None) -> list[dict]:
    """Roster rows for the DECK. Live tmux sessions always appear; agents known
    only to ORRERY Mail (gone / retired) appear when their last activity falls
    within `history_days` (None = every agent ever registered)."""
    started = phase_start = time.perf_counter()
    timings = defaultdict(float)

    def record_timing(label):
        nonlocal phase_start
        now = time.perf_counter()
        timings[label] += now - phase_start
        phase_start = now

    sessions = _display_tmux_state()
    record_timing("tmux")
    try:
        mail_agents, mail_instr = agentmail_state(instruction_names=sessions)
    except TypeError:
        mail_agents, mail_instr = agentmail_state()
    registrations = _batched_registrations()
    record_timing("mail")
    # One `ps` snapshot per refresh (4.5s TTL) shared by every registered
    # agent, Codex and Claude alike.
    process_tree = _process_tree_snapshot() if sessions else None
    codex_apps = _codex_app_runtimes()
    now = int(time.time())
    didx = _deliverables_index()  # {agent: [...]}（60秒キャッシュ）
    retired_names = _retired_names(_project_key()) if sessions else set()
    substitutions = _name_substitutions()
    persistent_profiles = _persistent_profiles()
    running_bridges = _persistent_bridges_for_display(
        _running_persistent_bridges(persistent_profiles), sessions, process_tree,
    )
    classifications = {}
    for name, session in sessions.items():
        state = _tmux_row_state(name, session, mail_agents.get(name), process_tree)
        if name in running_bridges:
            program = state[0]
            category = classify(name, session["cmd"], session["title"], True,
                                program=program, agent_alive=True)
            state = (program, category, True, None)
        classifications[name] = state
    with _TPATH_LOCK:
        claude_path_generation = _TPATH_GENERATION
    record_timing("inputs")
    screens, environment = _roster_tmux_observations(sessions, classifications)
    record_timing("pane_runtime")
    rows = []
    runtime_by_name = {}
    pane_bindings = {}
    claude_history_index = None
    project_key = _project_key()
    for name, s in sessions.items():
        m = mail_agents.get(name)
        program, cat, running, watcher_health = classifications[name]
        title = s["title"].strip()
        # ペインタイトルがコマンド名そのものや空ならライブ表示としては無意味
        live = ""
        if title and title not in (s["cmd"], name) and not title.startswith("/"):
            live = title
        if watcher_health is not None and not live and watcher_health.get("watcher_mode"):
            live = f"watcher: {watcher_health['watcher_mode']}"
        last_active = max(
            s["activity"],
            m["last_active"] if m else 0,
        )
        record_timing("rows")
        # 稼働中はペイン直読みの runtime（HP・状態・経過時間・窓）を一括取得。
        # 4.5s TTL キャッシュ済みなので graph_payload との重複呼び出しは無料。
        rt = _roster_runtime(name, s, program, screens) if running else {}
        record_timing("pane_runtime")
        runtime_by_name[name] = rt
        reader_fields = {}
        phase = rt.get("_reader_compaction")
        if phase and phase[0] == {"claude-code": "claude", "codex-cli": "codex"}.get(program, program):
            reader_fields["reader_phase"] = "compacting"
            if phase[1]:
                reader_fields["reader_phase_elapsed"] = phase[1]
        rows.append(
            {
                "name": name,
                "project_key": registrations.project_by_name.get(name) if registrations else None,
                "category": cat,
                "running": running,
                "attached": s["attached"],
                # Exact same-name presence in ORRERY Mail is the identity link.
                # tmux client attachment is a separate UI/safety signal and
                # must never imply that registration succeeded.
                "mail_linked": m is not None,
                # Alive here, retired over there. The sweep cannot see tmux;
                # this side can, so this side is where the contradiction shows
                # up. Reported, never repaired on its own — the agent is still
                # having a conversation, and silently changing its state is
                # how "it looked fine" happens.
                "retired_but_alive": name in retired_names,
                # The name we asked ORRERY Mail for, when it granted a different
                # one. Empty for everybody else.
                "requested_name": substitutions.get(name, ""),
                "cmd": s["cmd"],
                "live": live,
                **_agent_model_fields(rt.get("pane_model"), (m or {}).get("model_raw"), program,
                                      registered_display=(m or {}).get("model")),
                "program": program,
                "ctx_window": (rt.get("ctx_window") if program in harness_runtime.HARNESSES else
                               rt.get("ctx_window") or _ctx_window(
                                   (m or {}).get("model_raw") or (m or {}).get("model"))),
                "ctx_used": rt.get("ctx_used"),
                "act_state": rt.get("act_state"),
                "provider_stall": _provider_stall_view(name, s) if running else None,
                "work_disp": rt.get("work_disp"),
                "last_disp": rt.get("last_disp"),
                "task": (m or {}).get("task", ""),
                "instruction": mail_instr.get(name),
                "deliv": len(didx.get(name, [])),
                "mail_active": m["last_active"] if m else None,
                "last_active": last_active,
                "last_active_rel": _rel(last_active, now),
                "created": s["created"],
                "surface": "tmux",
                **reader_fields,
            }
        )
        if _INSTANCE_SCOPE is not None:
            binding = None
            agent_id = m.get("mail_agent_id") if registrations and m else None
            if agent_id is not None:
                if program in {"claude", "claude-code"} and claude_history_index is None:
                    claude_history_index = claude_history.ReceiptIndex(SESSION_INDEX_DIR, roster=True)
                binding = _instance_pane_binding(rows[-1], s, agent_id, now=time.time(),
                                                 claude_index=claude_history_index, include_decode=True,
                                                 cache_files=True)
            if binding is not None:
                pane_bindings[name] = binding
            _add_mail_observation(rows[-1], agent_id if binding is not None else None,
                                  observed=binding is not None)
        record_timing("rows")
    # 2nd pass: tmux 不在の ORRERY Mail 登録 (retired / gone) も rows に含める。
    # これが無いと kill 直後の retired agent が deck の showAll でも見えず、
    # 検索・resume の起点が失われる (2026-05-20 ユーザー報告)。
    pane_rows = {row["name"]: i for i, row in enumerate(rows)}
    unbound_panes = set()
    history_owners = {}
    if project_key:
        failures = _recent_spawn_failures()
        con = None
        try:
            con = _db()
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            # 既定は過去30日に絞って historical noise を除外（全件出すと deck が
            # 飽和する）。DECK の history セレクタが 7d / 30d / all を選ぶ。
            retired_at = "a.retired_at" if _has_retired_at() else "NULL"
            live_ids = tuple(bridge.agent_id for bridge in running_bridges.values())
            cutoff_sql, cutoff_params = _history_cutoff(history_days, live_ids=live_ids)
            cur.execute(
                f"""
                SELECT a.id, a.name, a.model, a.program, a.task_description, a.last_active_ts,
                       {retired_at} AS retired_at
                FROM agents a
                JOIN projects p ON a.project_id = p.id
                WHERE p.human_key = ?
                  AND COALESCE(a.program, '') != 'peer-mail'
                  {cutoff_sql}
                ORDER BY a.last_active_ts DESC
                """,
                (project_key, *cutoff_params),
            )
            for r in cur.fetchall():
                pane_row = pane_rows.get(r["name"])
                notice = failures.get((r["name"], r["id"]))
                if pane_row is not None:
                    if _INSTANCE_SCOPE is None or rows[pane_row]["mail_agent_id"] == r["id"]:
                        # Failed cleanup can leave the original pane behind.
                        if notice and (rows[pane_row]["created"] or 0) <= notice[0]:
                            rows[pane_row].update(notice[1])
                        continue
                la = _iso_to_epoch(r["last_active_ts"])
                retired = r["retired_at"] is not None
                row = {
                    "name": r["name"],
                    "project_key": project_key,
                    "category": "retired" if retired else "gone",
                    "running": False, "attached": False, "mail_linked": False,
                    "cmd": "", "live": "",
                    **_agent_model_fields(None, r["model"], r["program"]),
                    "program": r["program"] or "",
                    "ctx_window": None if r["program"] in harness_runtime.HARNESSES else _ctx_window(r["model"]),
                    "ctx_used": None, "act_state": None,
                    "work_disp": None, "last_disp": None,
                    "task": r["task_description"] or "",
                    "instruction": None,
                    "deliv": len(didx.get(r["name"], [])),
                    "mail_active": la,
                    "last_active": la, "last_active_rel": _rel(la, now),
                    "created": 0, "retired": retired,
                    "surface": "tmux",
                }
                # A Codex App runtime has no tmux pane.  It may still be a
                # live dashboard agent, but only provider-validated snapshots
                # are allowed to promote it from gone/retired.
                runtime = None if retired else codex_apps.get(r["name"])
                if _INSTANCE_SCOPE is not None and runtime and not _instance_app_matches(runtime, r["id"], project_key):
                    runtime = None
                if runtime:
                    _apply_codex_app_runtime(row, runtime)
                if _INSTANCE_SCOPE is not None:
                    _add_mail_observation(row, r["id"], observed=runtime is not None)
                bridge = running_bridges.get(r["name"])
                if not row["running"] and bridge is not None and bridge.agent_id == r["id"]:
                    row.update(category="agent", running=True)
                    if pane_row is None:
                        row["terminal"] = False
                    if bridge.dot:
                        row.update(
                            provider=_EVENT_SINK_PROVIDERS.get(row["program"], "dot"),
                            effort_unavailable="unsupported",
                            resume_capability="unsupported_provider",
                            permission_resume_supported=False,
                        )
                        if _INSTANCE_SCOPE is not None:
                            _add_mail_observation(row, r["id"], observed=True)
                        else:
                            row["observation"] = {"state": "observed", "reason": None}
                if not row["running"] and notice:
                    row.update(notice[1])
                if row["category"] in {"retired", "gone"} and pane_row is None and r["name"] not in codex_apps:
                    history_owners[id(row)] = (r["id"], r["retired_at"])
                if pane_row is None:
                    rows.append(row)
                else:
                    # Keep one display row for the name. An unbound pane
                    # cannot hide the Mail registration or supply its state.
                    rows[pane_row] = row
                    unbound_panes.add(r["name"])
                    runtime_by_name.pop(r["name"], None)
        except Exception:
            pass  # 失敗しても tmux ベースの rows は返す
        finally:
            if con is not None:
                con.close()
        cutoff = None if history_days is None else now - history_days * 86400
        for name, last_active in _unregistered_legacy_children(project_key, {r["name"] for r in rows}, cutoff=cutoff):
            row = dict(name=name, project_key=project_key, category="gone", running=False,
                       attached=False, mail_linked=False, retired=False, surface="tmux",
                       program="", provider="", model="", model_raw="", task="", cmd="", live="",
                       instruction=None, created=0,
                       last_active=last_active, last_active_rel=_rel(last_active, now),
                       deliv=0, display_only=True, resume_capability="legacy_state_incomplete")
            if _INSTANCE_SCOPE is not None:
                _add_mail_observation(row, None, observed=False)
            rows.append(row)
    _add_open_stickers(rows)
    record_timing("mail_history")

    action_launches = {
        row["name"]: fields for row in rows
        if row["category"] in {"agent", "finished"} and row["name"] in sessions
        and row["name"] not in unbound_panes
        if (fields := _action_launch_fields(sessions[row["name"]], row["program"], process_tree)) is not None
    }
    births = _action_process_births(
        {pid for fields in action_launches.values() for pid in fields[3:5]}, display=True,
    )
    for row in rows:
        fields = action_launches.get(row["name"])
        revision = _action_launch_revision(fields, births)
        if revision is not None:
            row["session_action_revision"] = revision
            row["session_action_pane"] = hashlib.sha256(
                json.dumps([fields[:4], births[fields[3]]]).encode()).hexdigest()

    screen_launches = (_card_screen_launches() if any(
        row["running"] and row.get("program") in ("", "claude", "claude-code", "antigravity", *harness_runtime.HARNESSES)
        for row in rows) else {})
    annotations = _annotations()
    observed_now = time.time()
    codex_catalog = ()
    if any(row.get("program") in _CODEX_PROGRAMS
           and (model := runtime_by_name.get(row["name"], {}).get("codex_card_model"))
           and not codex_models.is_model_id(model) for row in rows):
        codex_catalog = (*codex_models.DEFAULT_MODELS, *codex_models.discover_models())
    card_fields = (_agent_card_fields if rotation_evidence is None
                   else functools.partial(_agent_card_fields, rotation_evidence=rotation_evidence))
    physical_db = os.path.realpath(DB_PATH) if DB_PATH else None
    physical_children = os.path.join(os.path.realpath(RUNTIME_DIR), "child-agents")
    poll_fs = _PollFsCache()
    cache_scope = (DB_PATH, physical_db, poll_fs.directory_identity(physical_db) if physical_db else None, project_key,
                   getattr(_INSTANCE_SCOPE, "mail_instance_id", None),
                   getattr(_INSTANCE_SCOPE, "internal_keys", None),
                   RUNTIME_DIR, SESSION_INDEX_DIR, CODEX_LAUNCH_DIR, CLAUDE_PROJECTS)
    browser_catalog_loaded = False

    @functools.cache
    def browser_catalog():
        try:
            return _permission_browser_catalog()
        except (OSError, RuntimeError, ValueError):
            return {}, {}, {}

    @functools.cache
    def browser_controls(browser_kind, configured, standalone, hermes_permission):
        catalog = browser_catalog() if configured else (None, {}, {})
        options, unavailable = _browser_control_options(
            browser_kind, *catalog, standalone=standalone, hermes_permission=hermes_permission)
        return options, unavailable, json.dumps(unavailable, sort_keys=True)

    @functools.cache
    def saved_card_config():
        helpers = tuple((directory, tuple(file_version(os.path.join(directory, script), follow_symlinks=True)
                                           for script in ("claude_chrome_policy.py", "child_tools.py", "child_resume.py",
                                                          "gemini_interactive.py", "native_connections.py")))
                        for directory in (HOOKS_DIR, os.path.join(os.path.dirname(HERE), "hooks")))
        descriptors = tuple(os.path.join(install, "connections", "local.json") for install in
                            (os.environ.get("AGENTSTACK_HOME") or os.path.expanduser("~/.agentstack"),
                             str(Path(HOOKS_DIR).parent)))
        resume_helper = _child_resume_helper_path()
        manifest = os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG")
        return (helpers, resume_helper, file_version(resume_helper, follow_symlinks=True),
                _file_target_version(os.path.join(os.path.dirname(resume_helper), "native_connections.py"))
                if resume_helper else None,
                directory_identity(os.path.join(RUNTIME_DIR, "child-agents")),
                tuple((path, file_version(path)) for path in descriptors),
                _env_text("AGENTSTACK_PERMISSION_RESIDENT_AGENTS"),
                any(key.startswith("CUA_DRIVER_") for key in os.environ),
                # codex_catalog is not an input: it names a running pane's model.
                manifest, _file_target_version(manifest), sys.platform)

    claude_snapshot = functools.cache(_claude_settings)

    def read_claude_settings(_path):
        settings = claude_snapshot()
        if settings is None:
            raise _child_tools_module().ToolsError("Cannot read Claude settings")
        return settings

    @functools.lru_cache(maxsize=128)
    def cua_reason(cwd):
        try:
            _child_tools_module()._copyable_definition("cua-driver", read_claude_settings(None), cwd)
        except Exception:
            return _CUA_MISSING_REASON
        return None

    @functools.lru_cache(maxsize=1024)
    def computer_controls(kind, source, cwd):
        unavailable = _computer_use_unavailable(
            {"harness_kind": kind, "computer_use_source": source, "cwd": cwd}, definition_reason=cua_reason)
        return unavailable, json.dumps(unavailable, sort_keys=True) if unavailable else None

    @functools.cache
    def terminal_adapter():
        return _terminal_adapter()

    @functools.cache
    def claude_catalog_key():
        return _claude_transcript_catalog_key(refresh=True)

    claude_candidate_versions = functools.cache(_claude_transcript_file_versions)

    @functools.cache
    def claude_search_windows(activity):
        return claude_candidate_versions().search_windows(activity)

    @functools.cache
    def claude_negative_names():
        return {row["name"] for row in rows if id(row) in history_owners
                and isinstance(resolution := _TPATH_CACHE.get(row["name"]), _ClaudeTranscriptResolution)
                and resolution.path is None}

    @functools.cache
    def claude_transcript_scores(path, version):
        return _claude_transcript_scores(path, version, claude_negative_names())

    def clear_claude_poll_caches():
        claude_search_windows.cache_clear()
        claude_candidate_versions.cache_clear()
        claude_transcript_scores.cache_clear()
        claude_negative_names.cache_clear()

    @functools.cache
    def register_parameters():
        return _mcp_tool_parameters("register_agent", refresh=True)

    codex_available = functools.cache(_codex_resume_available)
    codex_child_home = functools.partial(_codex_resume_child_home, temporary_browser_probe={})

    @functools.cache
    def resume_config(kind):
        opens = _resume_opens_terminal()
        common = (opens, terminal_adapter() if opens else None,
                  os.environ.get("AGENTSTACK_TOOLS_CHANGE_GENERATION", ""))
        if kind in harness_runtime.HARNESSES:
            return (*common, SPAWN_SCRIPT, _file_target_version(SPAWN_SCRIPT))
        if kind == "claude":
            runner = _claude_resume_proxy_runner()
            settings = _env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json")
            return (*common, ABS_CLAUDE, os.path.exists(ABS_CLAUDE), runner,
                    _file_target_version(runner), os.access(runner, os.X_OK),
                    _file_target_version(os.path.join(HOOKS_DIR, "cleanup-child-agent.sh")),
                    settings, _claude_mcp_version(claude_snapshot()))
        if kind == "codex":
            install = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
            source = os.path.expanduser(os.environ.get("CODEX_HOME", "").strip() or "~/.codex")
            runner = os.path.expanduser(os.environ.get("AGENTSTACK_MCP_PROXY", "").strip() or os.path.join(
                install, "integrations", "codex_app", "plugin", "scripts", "run-mcp.sh"))
            overlay = os.environ.get("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "").strip()
            return (*common, source, os.path.realpath(source), os.path.isdir(source), runner,
                    _file_target_version(runner), os.access(runner, os.X_OK),
                    _file_target_version(os.path.join(source, "config.toml")), overlay,
                    _file_target_version(overlay), codex_available(install))
        if kind == "antigravity":
            return (*common, _is_wsl(),
                    _file_target_version(os.path.expanduser("~/.gemini/config/mcp_config.json")))
        return common

    record_timing("inputs")
    def enrich(row, *, deferred=False):
        nonlocal claude_history_index, browser_catalog_loaded
        owner = history_owners.get(id(row))
        if deferred:
            row = dict(row)
        name = row["name"]
        program = row.get("program")
        session = sessions.get(name) if name not in unbound_panes else None
        if session is not None and name in environment:
            session = {**session, "_display_environment": environment[name]}
        row['annot'] = annotations.get(name)
        def harness_metadata():
            return harness_runtime.metadata(RUNTIME_DIR, name, program)

        if owner and program in harness_runtime.HARNESSES and _valid(name):
            path = os.path.join(RUNTIME_DIR, "child-agents", name + ".json")
            row.update(_FINISHED_HARNESS_METADATA.get(
                (*cache_scope, name, owner, program),
                poll_fs.version_reader(lambda: poll_fs.file_version(path), lambda: file_version(path)),
                harness_metadata))
        else:
            row.update(harness_metadata())
        profile = _persistent_profile_display(
            persistent_profiles.get(name, []),
            bridge_running=row.get("terminal") is False or (name in sessions and name in running_bridges),
        )
        row.update(
            profile_provider=profile.get("profile_provider", ""),
            parentless=profile.get("parentless"),
            lifecycle=profile.get("lifecycle", "unknown"),
            interaction=profile.get("interaction", "unknown"),
        )
        if program in {"claude", "claude-code"} and claude_history_index is None:
            claude_history_index = claude_history.ReceiptIndex(SESSION_INDEX_DIR, roster=True)
        if not deferred:
            record_timing("cards")
        live_tmux = row["running"] and row["surface"] == "tmux"
        binding = pane_bindings.get(name)
        registration = None
        if registrations is not None and project_key and row.get("project_key") in (None, project_key):
            registered = registrations.by_project.get((project_key, name))
            if registered is not None and registered["program"] == program:
                candidate = {"agent_id": registered["id"], "project_key": project_key,
                             "program": registered["program"], "model": registered["model"]}
                if row.get("project_key") == project_key:
                    registration = candidate
                elif (_INSTANCE_SCOPE is None and live_tmux and session and program in _CODEX_PROGRAMS
                      and _codex_pane_launch_matches(name, session, candidate)):
                    # Establish ownership with a private receipt for the observed
                    # pane launch before granting the card access to its rollout.
                    binding = _codex_history_binding(name, now=observed_now,
                                                     pane_launch_id=session["codex_launch_id"], cache_files=True)
                    if binding["history_binding"] == "bound":
                        row["project_key"] = project_key
                        registration = candidate
        if binding is None:
            binding = _history_binding_fields(row, now=observed_now, claude_index=claude_history_index,
                                              session_state=session, reuse_stopped=not deferred and owner is None,
                                              versioned_stopped=bool(owner and registration and not deferred),
                                              registration=registration, fs=poll_fs,
                                              include_activity=live_tmux, include_decode=live_tmux,
                                              cache_files=True)
        if live_tmux:
            transcript_at = _transcript_active_at(row["program"], binding, observed_now)
            if transcript_at > row["last_active"]:
                row["last_active"] = transcript_at
                row["last_active_rel"] = _rel(transcript_at, int(observed_now))
        binding.pop("_transcript_activity", None)
        sample = binding.pop("_decode_sample", None)
        row.update(binding)
        row.update(_decode_card(sample, running=row["running"]))
        if not deferred:
            record_timing("transcripts")
        screen_launch = screen_launches.get(name) if name not in unbound_panes else None
        def read_card(**options):
            return card_fields(row, session or {}, runtime_by_name.get(name, {}), registration, codex_catalog,
                               screen_launch=screen_launch, process_tree=process_tree, **options)

        kind = agent_card.HARNESS_KIND.get(program)
        transcript = row.get("transcript_path")
        stopped = None
        if (owner and registration and owner[0] == registration["agent_id"] and _valid(name)
                and row["running"] is False and session is None and name not in codex_apps):
            stopped = _FinishedRosterRow(row, registration, (*cache_scope, owner), saved_card_config(),
                                         physical_children, fs=poll_fs)
        bound = row.get("history_binding") == "bound" and isinstance(transcript, str)
        if stopped is not None and kind in {"claude", "codex"} and bound:
            row.update(_FINISHED_CARDS.get(stopped.key, stopped.version_reader(stopped.card_version),
                                           lambda: read_card(include_decode=False, include_codex_cwd=False)))
            if kind == "codex":
                codex_meta = (_roster_codex_meta(transcript, fs=poll_fs) if transcript.endswith(".jsonl")
                              else _codex_meta(transcript))
                row["cwd"] = agent_card.absolute_cwd(codex_meta[1])
            row.update(_decode_card(_decode_for(kind, transcript, row.get("history_session_id"), fs=poll_fs),
                                    running=False))
        elif stopped is not None and not stopped.card_is_dynamic():
            row.update(_FINISHED_CARDS.get(stopped.key, stopped.version_reader(stopped.card_version), read_card))
        else:
            row.update(read_card())
        row.update(_stalled_turn_fields(row, observed_now))
        row.setdefault("permission_resume_supported", False)
        row.setdefault("permission_resume_reason", _PERMISSION_UNSUPPORTED)
        # A deferred answer may overlap a state change. Do not publish its
        # historical verdict into the short-lived shared capability cache.
        read_conversation_reason = None
        if owner is not None and program in {"claude", "claude-code"}:
            read_conversation_reason = functools.cache(functools.partial(
                _claude_conversation_reason, read_register_parameters=register_parameters))
        category = row.get("category") or ""
        claude_resolution = None
        if kind == "claude" and bound and category in _RESUME_CATEGORIES:
            # The scoped self receipt already proved this path. Preserve its
            # ownership against legacy searches and reuse it in the forecast.
            _remember_exact_claude_transcript(name, transcript, claude_path_generation)
            claude_resolution = (True, transcript, None)
        forecast = None
        if deferred or owner is not None or claude_resolution is not None:
            forecast = dict(
                terminal_adapter=terminal_adapter,
                read_conversation_reason=read_conversation_reason,
                read_claude_path=lambda name: claude_resolution or _cached_claude_transcript_path(
                    name, catalog_key=claude_catalog_key(), cache_files=True),
                read_transcript_cwd=_finished_claude_cwd,
            )

        def resume_fields():
            capability = _resume_capability_for_row(name, program or "", category=category, fresh_inputs=forecast)
            return {"resume_capability": capability, **_claude_row_mail_fields(
                {**row, "resume_capability": capability}, category=category, session_state=session or {},
                read_conversation_reason=read_conversation_reason)}

        forecast_path = launch_path = None
        resume_inputs = resume_config(kind) if stopped is not None else ()
        if stopped is not None and kind == "claude" and resume_inputs[:2] != (True, "none"):
            resolution = claude_resolution or _cached_claude_transcript_path(
                name, catalog_key=claude_catalog_key(), cache_files=True,
                read_candidates=claude_candidate_versions, read_windows=claude_search_windows,
                read_scores=claude_transcript_scores)
            forecast_path = resolution[1]
            launch_path = stopped.forecast_launch(forecast_path)
            forecast["read_claude_path"] = lambda _name: resolution
            forecast["read_claude_settings"] = read_claude_settings
            # A cwd can disappear without changing its conversation file.
            cwd = _finished_claude_cwd(forecast_path, fs=poll_fs) if forecast_path else None
            forecast["read_transcript_cwd"] = lambda _path: cwd
            resume_inputs += (resolution[0], forecast_path, cwd)
            if launch_path and cwd:
                resume_inputs += (poll_fs.realpath(cwd),)
        elif stopped is not None and kind == "codex":
            forecast["codex_history"] = binding
            forecast["read_codex_available"] = codex_available
            forecast["read_codex_child_home"] = codex_child_home
            if bound:
                forecast["codex_meta"] = codex_meta
                resume_inputs += (codex_meta,)
        elif stopped is not None and kind == "antigravity":
            forecast["read_antigravity_sid"] = lambda: row.get("history_session_id") if bound else None
        if (stopped is not None and (kind is not None or program == "selftest")
                and not stopped.forecast_is_dynamic(launch_path)):
            row.update(_FINISHED_RESUME.get((*stopped.key, resume_inputs),
                                            stopped.version_reader(stopped.resume_version, forecast_path, launch_path),
                                            resume_fields))
        else:
            row.update(resume_fields())
        if row.get("mail_status") == "unavailable":
            row.update(permission_resume_supported=False,
                       permission_resume_reason="Conversation-only resume has no saved permissions")
        elif row["permission_resume_supported"] and not row.get("permission_managed_launch") and row["resume_capability"] not in {
                "ready", "verification_required", "not_required"}:
            row.update(permission_resume_supported=False,
                       permission_resume_reason=_resume_unavailable(row["resume_capability"])["error"])
        browser_kind = "claude-code" if row.get("harness_kind") == "claude" else row.get("harness_kind")
        browser_catalog_loaded |= bool(row["permission_resume_supported"])
        hermes_permission = row.pop("_hermes_permission", None)
        if browser_kind == "hermes":
            hermes_permission = os.environ.get("AGENTSTACK_HERMES_PERMISSION") or hermes_permission
        browser_options, browser_unavailable, browser_version = browser_controls(
            browser_kind, browser_catalog_loaded, row.get("parent_state") == "top", hermes_permission)
        cwd = row.get("cwd")
        computer_unavailable, computer_version = computer_controls(
            row.get("harness_kind"), row.get("computer_use_source"), cwd if isinstance(cwd, str) else None)

        def read_controls():
            return agent_card.permission_controls(row, browser_options, browser_unavailable=browser_unavailable,
                                                  computer_unavailable=computer_unavailable) or {}

        if stopped is not None:
            inputs = (tuple(row.get(field) for field in _PERMISSION_CONTROL_FIELDS), browser_options,
                      browser_version, computer_version, hermes_permission)
            controls = _FINISHED_PERMISSION_CONTROLS.get(stopped.key, lambda: inputs, read_controls)
        else:
            controls = read_controls()
        if controls:
            row["permission_controls"] = controls
            if all(control["can_change"] for control in controls.values()):
                row["permission_batch"] = True
            if not any(control["can_change"] for control in controls.values()):
                reasons = dict.fromkeys(control["change_reason"] for control in controls.values() if control["change_reason"])
                row.update(permission_resume_supported=False,
                           permission_resume_reason=" · ".join(reasons) or _PERMISSION_UNSUPPORTED)
        sink_provider = _EVENT_SINK_PROVIDERS.get(program)
        if sink_provider is not None:
            row.update(provider=sink_provider, resume_capability="unsupported_provider",
                       permission_resume_supported=False)
            if row.get("running") is True:
                row.update(effort_unavailable="unsupported", terminal=False)
                if _INSTANCE_SCOPE is not None:
                    _add_mail_observation(row, row.get("mail_agent_id"), observed=True)
                else:
                    row["observation"] = {"state": "observed", "reason": None}
        return row

    def observe(row):
        signature = (
            row.get("act_state"),
            row.get("ctx_used"),
            _stable_live(row.get("live") or ""),
        )
        row["observed_active"] = _observe_activity(row["name"], signature, observed_now)

    deferred_ids = set()
    rotation_gone = []
    for row in rows:
        if row.get("display_only"):
            observe(row)
            continue
        # A historical row with no current runtime cannot become live through
        # card enrichment. Preserve its category/name for the retired list.
        if (defer_history
                and registrations is not None
                and row["category"] in {"gone", "retired"} and not row["running"]
                and row["name"] not in sessions and row["name"] not in codex_apps):
            deferred_ids.add(id(row))
            if rotation_evidence is not None and row["category"] == "gone":
                rotation_gone.append(row)
        else:
            enrich(row)
        observe(row)
        record_timing("cards")
    _prune_observed({row["name"] for row in rows})
    if rotation_evidence is not None:
        # Only a non-retired child can disqualify a rotation candidate, and
        # its parent may only be known after reading the saved launch.
        if rotation_evidence.pending:
            for row in rotation_gone:
                enrich(row)
                deferred_ids.remove(id(row))
        rotation_evidence.attach(rows)

    order = {
        "agent": 0,
        "finished": 1,
        "unnamed": 2,
        "warmup": 3,
        "infra": 4,
        "idle": 5,
        "gone": 6,
        "retired": 7,
    }
    rows.sort(
        key=lambda r: (
            order.get(r["category"], 9),
            0 if r["running"] else 1,
            -r["last_active"],
        )
    )
    record_timing("rows")
    elapsed = phase_start - started
    if elapsed > 2 or logging.getLogger().isEnabledFor(logging.DEBUG):
        top = sorted(timings.items(), key=lambda item: item[1], reverse=True)[:4]
        log = logging.warning if elapsed > 2 else logging.debug
        log(("Slow " if elapsed > 2 else "") + "/api/agents refresh total_ms=%.0f %s", elapsed * 1000,
            " ".join(f"{name}_ms={duration * 1000:.0f}" for name, duration in top))
    # Deferred enrichment starts with its own current inventory and scores.
    clear_claude_poll_caches()
    if deferred_ids:
        def complete():
            # Build new rows rather than mutate a payload a live request is
            # concurrently serializing. Historical details are display-only;
            # mutating endpoints always revalidate their target.
            completed = []
            # Bind history using the same registrations as the original rows,
            # even if a name has since been registered to a different owner.
            try:
                with _registration_batch(snapshot=registrations):
                    for row in rows:
                        if id(row) in deferred_ids:
                            row = enrich(row, deferred=True)
                        completed.append(row)
            finally:
                clear_claude_poll_caches()
            return completed

        return _DeferredAgentRows(rows, complete)
    return rows


def _rel(epoch: int, now: int) -> str:
    if not epoch:
        return "—"
    d = max(0, now - epoch)
    if d < 60:
        return f"{d}s 前"
    if d < 3600:
        return f"{d // 60}m 前"
    if d < 86400:
        return f"{d // 3600}h 前"
    return f"{d // 86400}d 前"


# --------------------------------------------------------------------------- #
# Graph (親子 + ORRERY Mail 通信網)
# --------------------------------------------------------------------------- #
_CODEX_APP_PROVIDER = CodexAppRuntimeProvider()
_CAPP_CACHE: dict = {"version": None, "map": {}}
_CAPP_RUN_STATES = frozenset(("registering", "working", "waiting", "blocked"))


def _codex_app_runtimes() -> dict[str, dict]:
    """Return provider-validated Codex App records keyed by agent name."""
    path = _CODEX_APP_PROVIDER.snapshot_path
    version = file_version(path, follow_symlinks=True)
    cached = _CAPP_CACHE.copy()
    if version is not None and (path, version) == cached["version"]:
        return cached["map"]
    records: dict[str, dict] = {}
    for snapshot in _CODEX_APP_PROVIDER.list_runtimes():
        rec = dict(snapshot.metadata)
        name = rec.get("agent_name")
        if not isinstance(name, str) or not name:
            continue
        previous = records.get(name)
        if previous and (previous.get("last_seen_at") or "") > (rec.get("last_seen_at") or ""):
            continue
        records[name] = rec
    if version is not None and version == file_version(path, follow_symlinks=True):
        _CAPP_CACHE.update(version=(path, version), map=records)
    return records


def _codex_app_live(rec: dict) -> dict:
    """Convert a provider record into the dashboard's live-state vocabulary."""
    state = str(rec.get("state") or "")
    seen = _iso_to_epoch(str(rec.get("last_seen_at") or "").replace("Z", ""))
    delta = max(0, int(time.time()) - seen) if seen else 99999
    # Bridge snapshots are write-on-change.  A once-working record that has not
    # been refreshed for ten minutes must not remain visibly active forever.
    if state in _CAPP_RUN_STATES and delta > 600:
        state = "dormant"
    running = state in _CAPP_RUN_STATES
    delivery = rec.get("delivery") or {}
    wake = str(delivery.get("wake_status") or "")
    live = f"Codex App · {state}" if wake in ("", "idle") else f"Codex App · wake:{wake}"
    return {
        "present": True, "running": running, "attached": False,
        "live": live, "state": "run" if running else "finished",
        "sig": round(max(0.0, min(1.0, 1.0 - delta / 480.0)), 3) if running else 0.0,
        "act_state": {"working": "work", "registering": "work", "waiting": "wait", "blocked": "ask"}.get(state),
        "surface": "codex-app",
    }


def _open_codex_app(name: str) -> dict:
    for snapshot in _CODEX_APP_PROVIDER.list_runtimes():
        if snapshot.metadata.get("agent_name") == name:
            result = _CODEX_APP_PROVIDER.perform(snapshot.external_id, "open")
            if result.ok:
                return {"ok": True, "action": "opened", "detail": "Codex App を前面化", **dict(result.details)}
            return {"ok": False, "error": result.error or "Codex App activation failed"}
    return {"ok": False, "error": "unknown Codex App runtime"}


_GRAPH_CACHE: dict = {}
_GRAPH_BUILD_LOCK = threading.Lock()


class _GraphMailScopeUnavailable(sqlite3.OperationalError):
    """No verified Mail snapshot is available for the instance graph."""


def _raw_graph(*, lineage_only: bool = False) -> dict:
    """graph_data.build_graph() を遅延 import + 8 秒キャッシュ。

    build_graph の集計をポーリングのたびに繰り返さないようにする。ただし
    新しい message が入ったら 8 秒を待たずに作り直す。comet は Mail の 4 秒の
    poll ですぐ飛ぶので、線の上の数がそれより最大約 13 秒遅れて増えていた。
    message が無い間は今までどおり 8 秒に1回だけ作る。

    Mail の印（graph_data.mail_mark）は build の前に読み、その build の結果に
    結びつける。build の途中に着いた message は、次の要求で作り直す。作り直しは
    lock の中で1本だけ走らせ、待っていた要求はその結果を使う。"""
    cache = _GRAPH_CACHE
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    import graph_data  # noqa: PLC0415  (lazy: 壊れても全体は落とさない)

    if _INSTANCE_SCOPE is not None:
        signature = _mail_db_signature()
        try:
            con = _db()
        except sqlite3.Error as exc:
            raise _GraphMailScopeUnavailable(str(exc)) from exc
        with con:
            return _cached_raw_graph(graph_data, con, lineage_only=lineage_only,
                                     connection_signature=signature, cache=cache)
    return _cached_raw_graph(graph_data, lineage_only=lineage_only, cache=cache)


def _cached_raw_graph(graph_data, con=None, *, lineage_only: bool = False,
                      connection_signature=None, cache=None) -> dict:
    cache = _GRAPH_CACHE if cache is None else cache
    read_args = {"connection": con} if con is not None else {}
    path = DB_PATH if con is not None else getattr(graph_data, "DB_PATH", DB_PATH)
    scope = (("instance", path, _INSTANCE_SCOPE.mail_instance_id, con.mail_project_id)
             if con is not None else ("project", path, getattr(graph_data, "PROJECT_HUMAN_KEY", "")))

    def recent(entry):
        return entry is not None and entry["scope"] == scope and time.time() - entry["ts"] < 8

    def reusable(entry, mark):
        return (recent(entry) and (lineage_only or not entry["lineage_only"])
                and (mark is None or mark == entry["mail"]))

    def signature():
        value = _mail_db_signature(path)
        # An instance read transaction was opened after this original mark.
        return value if con is None or value == connection_signature else None

    mark = graph_data.mail_mark(**read_args)
    entry = cache.get("entry")
    if reusable(entry, mark):
        return entry["data"]
    with _GRAPH_BUILD_LOCK:
        # A POST replaces the holder. An in-flight build can publish only
        # to the holder it captured before opening the snapshot.
        mark = graph_data.mail_mark(**read_args)
        entry = cache.get("entry")
        if reusable(entry, mark):
            return entry["data"]

        now = time.time()
        revision = signature() if lineage_only else None
        if lineage_only:
            data = graph_data.build_graph(lineage_only=True, **read_args)
            if revision is not None and signature() != revision:
                revision = None
        elif (mark is not None and recent(entry) and entry["lineage_only"]
              and entry["mail"] == mark and entry["revision"] is not None
              and entry["revision"] == signature()):
            data = graph_data.build_graph(lineage=entry["data"], **read_args)
            if signature() != entry["revision"]:
                data = graph_data.build_graph(**read_args)
        else:
            data = graph_data.build_graph(**read_args)

        # An unavailable full read must not erase a recent usable lineage.
        unavailable = data.get("error") or (mark is None and not data.get("nodes"))
        if con is not None and not data.get("error"):
            data["mail_instance_id"] = getattr(con, "mail_instance_id", None) or _INSTANCE_SCOPE.mail_instance_id
        if unavailable and recent(entry):
            return data
        cache["entry"] = dict(ts=now, scope=scope, mail=mark, lineage_only=lineage_only,
                              data=data, revision=revision if not unavailable else None)
        return data


def mobile_mail_payload(window: str) -> tuple[int, dict]:
    """Metadata for the opt-in reader."""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from mobile_projection import WINDOWS
    if window not in WINDOWS:
        return 400, {'status': 'unavailable', 'error': 'invalid_window'}
    if not DB_PATH or not os.path.isfile(DB_PATH):
        return 503, {'status': 'unavailable', 'error': 'mail_unavailable'}
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import graph_data
        with _db() as con:
            project_id = graph_data._resolve_project_id(con)
            with graph_data.mobile_mail_read(con):
                payload = graph_data.mobile_mail_metadata(con, project_id, window)
            if _INSTANCE_SCOPE is not None:
                payload = {
                    **payload,
                    "scope_mode": "instance",
                    "mail_instance_id": getattr(con, "mail_instance_id", None) or _INSTANCE_SCOPE.mail_instance_id,
                }
        return 200, payload
    except (OSError, sqlite3.Error, LookupError):
        return 503, {'status': 'unavailable', 'error': 'mail_unavailable'}


def mobile_mail_content_payload(route,query):
    """Finite loopback reader API. No generic SQL, body export or ACK actions."""
    if HERE not in sys.path:sys.path.insert(0,HERE)
    from mobile_projection import WINDOWS,EVENT_KEY,endpoint
    window=query.get('window',['day'])[0]
    allowed={'window','event','mode','peer'} if route=='message' else {'cursor'} if route=='cache' else {'window','cursor','a','b','direction','shadow'}
    if set(query)-allowed or any(len(v)!=1 for v in query.values()) or window not in WINDOWS:return 400,{'error':'invalid_mail_query'}
    cursor=query.get('cursor',[None])[0];pair=None;direction=query.get('direction',['both'])[0]
    shadow=query.get('peer',[None])[0] if route=='message' else None
    include_shadow=route=='page' and query.get('shadow',[None])[0]=='1'
    if route=='page' and 'shadow' in query and not include_shadow:return 400,{'error':'invalid_mail_query'}
    if cursor is not None and not EVENT_KEY.fullmatch(cursor):return 400,{'error':'invalid_cursor'}
    if route=='message':
        if not EVENT_KEY.fullmatch(query.get('event',[''])[0]) or query.get('mode',['content'])[0] not in {'content','revision','subject'}:return 400,{'error':'invalid_event'}
        if shadow is not None and (endpoint(shadow,shadow=True)!=shadow or '@' not in shadow):return 400,{'error':'invalid_event'}
    if route=='page' and set(query)&{'a','b','direction'}:
        pair=(query.get('a',[''])[0],query.get('b',[''])[0])
        if not {'a','b','direction'}<=set(query) or not all(endpoint(n,shadow=True) for n in pair) or direction not in {'both','forward','reverse'}:return 400,{'error':'invalid_pair'}
    if not DB_PATH or not os.path.isfile(DB_PATH):return 503,{'error':'mail_unavailable'}
    try:
        import graph_data
        with _db() as con:
            pid=graph_data._resolve_project_id(con)
            if route=='message':value=graph_data.mobile_mail_detail(con,pid,window,query['event'][0],mode=query.get('mode',['content'])[0],shadow=shadow)
            elif route=='cache':value=graph_data.mobile_mail_cache_page(con,pid,cursor)
            else:value=graph_data.mobile_mail_page(con,pid,window,cursor,pair=pair,direction=direction,include_shadow=include_shadow)
            if _INSTANCE_SCOPE is not None:
                value={
                    **value,
                    "scope_mode": "instance",
                    "mail_instance_id": getattr(con, "mail_instance_id", None) or _INSTANCE_SCOPE.mail_instance_id,
                }
        return 200,value
    except LookupError:return 410,{'error':'mail_event_or_cursor_expired'}
    except ValueError:return 400,{'error':'invalid_mail_query'}
    except (OSError,sqlite3.Error):return 503,{'error':'mail_unavailable'}


# エージェント名 -> 成果物 LOG の索引（60秒キャッシュ）。
# LOG_*.md の frontmatter `agent:` がノード名と一致するものを成果物とみなす。
_DELIV_CACHE: dict = {"ts": 0.0, "key": None, "map": None}
_DELIV_REFRESH_LOCK = threading.Lock()
_DELIV_BASE_CACHE: dict = {"cwd": None, "base": None}
_AGENT_FM_RE = re.compile(r"^agent:\s*(.+?)\s*$", re.M)


def _deliverable_roots() -> list[str]:
    """Return configured or inherited roots that may contain ``LOG_*.md``.

    An explicit colon-separated ``AGENTSTACK_DELIVERABLE_ROOTS`` list is the
    source of truth. Instance scope can inherit roots saved by cutover.
    In project scope the log skill's fallback contract is
    used: ``logs/`` below the configured project.  With no project path, the
    server's cwd is resolved to its git root once and then used as the fallback.
    ``AGENTSTACK_VAULT`` remains a link-integration hint; it is not a private
    directory-layout convention.
    """
    configured = os.environ.get("AGENTSTACK_DELIVERABLE_ROOTS", "").strip()
    if configured:
        candidates = configured.split(os.pathsep)
    elif _INSTANCE_SCOPE is not None:
        inherited = os.environ.get("AGENTSTACK_LEGACY_DELIVERABLE_ROOT", "").strip()
        candidates = inherited.split(os.pathsep) if inherited else _INSTANCE_SCOPE.legacy_deliverable_roots
        if (not candidates and PROJECT_KEY in _INSTANCE_SCOPE.internal_keys and os.path.isabs(PROJECT_KEY)
                and PROJECT_KEY != _SCOPE_API["PUBLIC_INSTANCE_KEY"]):
            candidates = [os.path.join(PROJECT_KEY, "logs")]
    else:
        base = PROJECT_KEY if os.path.isabs(PROJECT_KEY) else ""
        if not base:
            base = VAULT if os.path.isabs(VAULT) else ""
        if base:
            base = os.path.realpath(os.path.expanduser(base))
        else:
            cwd = os.path.realpath(os.getcwd())
            base = (
                _DELIV_BASE_CACHE.get("base")
                if _DELIV_BASE_CACHE.get("cwd") == cwd else None
            )
            if not base:
                base = cwd
                try:
                    result = subprocess.run(
                        ["git", "-C", cwd, "rev-parse", "--show-toplevel"],
                        capture_output=True,
                        text=True,
                        timeout=2,
                        check=False,
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        base = result.stdout.strip()
                except (OSError, subprocess.SubprocessError):
                    pass
                _DELIV_BASE_CACHE.update(cwd=cwd, base=base)
        candidates = [os.path.join(base, "logs")]

    roots: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        candidate = candidate.strip()
        if not candidate:
            continue
        root = os.path.realpath(os.path.expanduser(candidate))
        if os.path.isdir(root) and root not in seen:
            seen.add(root)
            roots.append(root)
    return roots


def _deliverable_location(path: str, real_path: str, root: str, vault_root: str) -> tuple[str, str]:
    """Return ``(relative_path, obsidian_vault_name)`` for one result."""
    if vault_root:
        try:
            if os.path.commonpath([real_path, vault_root]) == vault_root:
                return (
                    os.path.relpath(real_path, vault_root),
                    os.path.basename(os.path.normpath(vault_root)),
                )
        except ValueError:
            pass
    return os.path.relpath(path, root), ""


def _deliverable_signature(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _deliverable_stat(path):
    try:
        return os.stat(path)
    except OSError:
        return None


def _deliverable_header(path, previous):
    info = _deliverable_stat(path)
    if info is not None and not stat.S_ISREG(info.st_mode):
        return None
    signature = _deliverable_signature(info) if info is not None else None
    if signature is not None and previous is not None and previous[0] == signature:
        return signature, previous[1], int(info.st_mtime)

    observed = None
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            head = fh.read(800)
            if signature is not None:
                try:
                    observed = _deliverable_signature(os.fstat(fh.fileno()))
                except OSError:
                    pass
    except OSError:
        return None

    match = _AGENT_FM_RE.search(head)
    agent = match.group(1).strip().strip('"').strip("'") if match else ""
    info = _deliverable_stat(path)
    # A readable log still has an entry when its mtime is unavailable. Only
    # reuse headers verified against the file version before and after the read.
    if info is None or signature != observed or signature != _deliverable_signature(info):
        signature = None
    return signature, agent, int(info.st_mtime) if info is not None else 0


_DELIV_FULL_SCAN_SECONDS = 600


def _deliverable_directory_entries(root, previous, current, *, force=False):
    """Reconcile directory names by metadata; always recheck known child dirs.

    Directory mtime is not a file-content change detector. Every candidate
    LOG file is still stat'ed separately by the caller. Periodic full scans
    cover filesystems whose directory metadata is unreliable.
    """
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            # Match os.walk(followlinks=False), including a directory replaced
            # by a symlink since the last index refresh.
            info = os.stat(directory, follow_symlinks=False)
            if not stat.S_ISDIR(info.st_mode):
                continue
            signature = _deliverable_signature(info)
            old = previous.get(directory)
            if not force and old is not None and old[0] == signature:
                _, dirs, files = old
                current[directory] = old
            else:
                dirs, files = [], []
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if entry.is_dir(follow_symlinks=False):
                            dirs.append(entry.path)
                        elif entry.name.startswith("LOG_") and entry.name.endswith(".md"):
                            files.append(entry.name)
                # Do not reuse an enumeration concurrent with a rename/write.
                # The next refresh retries even if no further changes occur.
                try:
                    observed = _deliverable_signature(os.stat(directory, follow_symlinks=False))
                except OSError:
                    observed = None
                if observed == signature:
                    current[directory] = (signature, tuple(dirs), tuple(files))
            yield directory, files
            pending.extend(reversed(dirs))
        except OSError:
            # A vanished or inaccessible directory is absent from this index;
            # do not retain a stale subtree or a failed listing.
            continue


def _deliverables_index() -> dict:
    """Refresh the index once per TTL, re-reading only changed LOG files.

    Re-enumerate changed directories, re-stat all known LOG candidates, and
    periodically reconcile the complete tree. Removal, rename, symlink changes
    and scope changes must not be hidden by an unchanged file cache.
    """
    with _DELIV_REFRESH_LOCK:
        now = time.time()
        roots = _deliverable_roots()
        vault_root = os.path.realpath(VAULT) if VAULT else ""
        cache_key = (tuple(roots), vault_root)
        cached = _DELIV_CACHE["map"]
        same_scope = _DELIV_CACHE.get("key") == cache_key
        if cached is not None and same_scope and 0 <= now - _DELIV_CACHE["ts"] < 60:
            return cached

        previous = _DELIV_CACHE.get("files", {}) if same_scope else {}
        previous_dirs = _DELIV_CACHE.get("directories", {}) if same_scope else {}
        last_full_scan = _DELIV_CACHE.get("full_scan_ts", 0.0)
        force_scan = not same_scope or not 0 <= now - last_full_scan < _DELIV_FULL_SCAN_SECONDS
        current = {}
        current_dirs = {}
        idx: dict[str, list] = {}
        seen_files: set[str] = set()
        for root in roots:
            for dp, fns in _deliverable_directory_entries(
                root, previous_dirs, current_dirs, force=force_scan
            ):
                for fn in fns:
                    fp = os.path.join(dp, fn)
                    real_fp = os.path.realpath(fp)
                    if real_fp in seen_files:
                        continue
                    seen_files.add(real_fp)
                    header = _deliverable_header(fp, previous.get(real_fp))
                    if header is None:
                        continue
                    signature, ag, mtime = header
                    if signature is not None:
                        current[real_fp] = (signature, ag)
                    if not ag:
                        continue
                    rel, vault_name = _deliverable_location(fp, real_fp, root, vault_root)
                    idx.setdefault(ag, []).append(
                        {"title": fn[:-3], "rel": rel, "vault": vault_name,
                         "mtime": mtime}
                    )
        for v in idx.values():
            v.sort(key=lambda x: -x["mtime"])
        _DELIV_CACHE.update(ts=time.time(), key=cache_key, map=idx, files=current,
                            directories=current_dirs,
                            full_scan_ts=now if force_scan else last_full_scan)
        return idx


# --------------------------------------------------------------------------- #
# Role annotations（ノードの「タスク内役割」ラベル: delegate 構図）
#   $AGENTSTACK_RUNTIME_DIR/annotations.json =
#       {agent_name: {"role": str, "group": str, "task": str?}}
#   tmux/agent-mail には無い情報を read-time に重ねる。色は spawn 系統に予約済
#   なので役割は色で塗らず、ノード下のチップ文字で表現（UI 規約に従う）。
#   Older stores may still carry an "emoji" field; readers ignore it and the
#   next write drops it. There is no migration step.
# --------------------------------------------------------------------------- #
ANNOT_PATH = os.path.join(RUNTIME_DIR, "annotations.json")
LEGACY_ANNOT_PATH = os.path.join(HERE, "annotations.json")
_ANNOT_UNSET = object()
_ANNOT_LIMITS = {'role': 40, 'group': 24, 'task': 200}
_ANNOT_CACHE: dict = {"path": "", "version": None, "data": {}}
_ANNOT_LOCK = threading.Lock()


def _annotation_read_path() -> str:
    """Return the canonical store, falling back to the pre-runtime location.

    Once the runtime file exists it always wins.  This keeps a legacy install
    readable until the next annotation write migrates the complete store.
    """
    if os.path.isfile(ANNOT_PATH):
        return ANNOT_PATH
    if os.path.isfile(LEGACY_ANNOT_PATH):
        return LEGACY_ANNOT_PATH
    return ANNOT_PATH


def _annotations() -> dict:
    """{agent_name: {role, group, task?}} を返す。ファイル変更時に再読込。

    `{name: {...}}` の素形式と `{"agents": {name: {...}}}` ラッパの両対応。
    壊れた JSON / 不在は空 dict（チップを出さないだけで全体は落とさない）。
    A legacy "emoji" field is deliberately not read: role labels are text-only."""
    path = _annotation_read_path()
    version = file_version(path, follow_symlinks=True)
    if version is None:
        _ANNOT_CACHE.update(path="", version=None, data={})
        return {}
    previous = _ANNOT_CACHE.copy()
    if path == previous.get("path") and version == previous.get("version"):
        return previous["data"]
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        if path == previous.get("path"):
            return previous.get("data") or {}
        return {}
    data: dict[str, dict] = {}
    if isinstance(raw, dict):
        src = raw.get("agents") if isinstance(raw.get("agents"), dict) else raw
        for name, v in src.items():
            if not isinstance(name, str) or not isinstance(v, dict):
                continue
            role = str(v.get("role", "")).strip()[:40]
            group = str(v.get("group", "")).strip()[:24]
            task = str(v.get("task") or "").strip()[:200]
            if role or group or task:
                data[name] = {"role": role, "group": group}
                if task:
                    data[name]['task'] = task
    _ANNOT_CACHE.update(path=path, version=version, data=data)
    return data


# --------------------------------------------------------------------------- #
# Name substitutions
#   $AGENTSTACK_RUNTIME_DIR/name-substitutions.json =
#       {registered_name: {"requested": str, "ts": str}}
#
#   ORRERY Mail does not always register the name it was asked for; which names
#   it honours depends on its version. The agent then runs fine under a name
#   nobody else can address it by, and the only trace is a missing portrait —
#   a face is easy to read as a style choice, not as a fault. So the fact is
#   recorded where it is known (at spawn) and stated in the UI, rather than
#   left to be inferred from an absence.
# --------------------------------------------------------------------------- #
SUBST_PATH = os.path.join(RUNTIME_DIR, "name-substitutions.json")
_SUBST_CACHE: dict = {"mtime": -1.0, "data": {}}
_SUBST_LOCK = threading.Lock()


def _same_agent_name(left: str, right: str) -> bool:
    """Names that differ only by separators or case are the same identity.

    ORRERY Mail may hand back ``AaaBbb`` for a requested ``Aaa-Bbb``. Treating
    that as a substitution paints a healthy agent amber and says the wrong
    name was granted, so the comparison ignores hyphens, whitespace and case.
    """
    def norm(value: str) -> str:
        return re.sub(r"[\s-]+", "", str(value or "")).casefold()
    return norm(left) == norm(right)


def _name_substitutions() -> dict:
    """{registered: requested}. Missing or corrupt file means no claims made."""
    try:
        mt = os.path.getmtime(SUBST_PATH)
    except OSError:
        _SUBST_CACHE.update(mtime=-1.0, data={})
        return {}
    if mt == _SUBST_CACHE["mtime"]:
        return _SUBST_CACHE["data"]
    try:
        with open(SUBST_PATH, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return _SUBST_CACHE.get("data") or {}
    data: dict[str, str] = {}
    if isinstance(raw, dict):
        for name, entry in raw.items():
            if not isinstance(name, str):
                continue
            requested = ""
            if isinstance(entry, dict):
                requested = str(entry.get("requested", "")).strip()[:128]
            elif isinstance(entry, str):
                requested = entry.strip()[:128]
            if requested and not _same_agent_name(requested, name):
                data[name] = requested
    _SUBST_CACHE.update(mtime=mt, data=data)
    return data


def _record_name_substitution(registered: str, requested: str) -> None:
    """Persist that a requested identity was not the one granted.

    Best effort by design: failing to write this must not fail a spawn that
    otherwise worked. It is logged either way.
    """
    if not registered or not requested or _same_agent_name(registered, requested):
        return
    try:
        with _SUBST_LOCK:
            try:
                with open(SUBST_PATH, "r", encoding="utf-8") as f:
                    store = json.load(f)
            except (OSError, ValueError):
                store = {}
            if not isinstance(store, dict):
                store = {}
            store[registered] = {
                "requested": requested,
                "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            os.makedirs(RUNTIME_DIR, exist_ok=True)
            tmp = f"{SUBST_PATH}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(store, f, indent=2, ensure_ascii=False)
            os.replace(tmp, SUBST_PATH)
    except OSError as e:
        logging.warning("could not record name substitution %r->%r: %s",
                        requested, registered, e)


def _write_annotation(name: str, role=_ANNOT_UNSET, group=_ANNOT_UNSET,
                      task=_ANNOT_UNSET) -> dict:
    """Patch one annotation atomically; omitted fields retain their values.

    Explicit empty strings clear fields. Remove the entry only when every
    field is empty. Migrate the legacy store on the next successful write.
    A legacy "emoji" field is dropped here rather than carried forward.
    """
    if not isinstance(name, str) or not name or _NAME_RE.fullmatch(name) is None:
        return {"ok": False, "error": "invalid name"}
    updates = dict(role=role, group=group, task=task)
    if any(value is not _ANNOT_UNSET and value is not None and not isinstance(value, str)
           for value in updates.values()):
        return {'ok': False, 'error': 'annotation fields must be strings'}
    with _ANNOT_LOCK:
        source_path = _annotation_read_path()
        try:
            with open(source_path, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if not isinstance(raw, dict):
                raw = {}
        except (OSError, ValueError):
            raw = {}
        wrapped = isinstance(raw.get("agents"), dict)
        store = raw["agents"] if wrapped else raw
        previous = store.get(name) if isinstance(store.get(name), dict) else {}
        annotation = {
            field: str((previous.get(field, '') if value is _ANNOT_UNSET else value) or '').strip()[:_ANNOT_LIMITS[field]]
            for field, value in updates.items()
        }
        removed = False
        if any(annotation.values()):
            # Preserve the legacy shape when no task override is present.
            if not annotation['task']:
                annotation.pop('task')
            store[name] = annotation
        else:
            store.pop(name, None)
            removed = True
        out = {"agents": store} if wrapped else store
        os.makedirs(os.path.dirname(ANNOT_PATH), exist_ok=True)
        tmp = ANNOT_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=2)
        os.replace(tmp, ANNOT_PATH)
    _ANNOT_CACHE.update(path="", version=None)  # 次回 _annotations で強制再読込
    if removed:
        return {"ok": True, "removed": name}
    return {"ok": True, "annot": {"name": name, **annotation}}


def _update_agent_role(payload: dict) -> tuple[int, dict]:
    name, role = payload.get("name"), payload.get("role")
    if (not set(payload) <= {"name", "role", "task"}
            or not {"name", "role"} <= set(payload)
            or not isinstance(name, str) or not _valid(name)
            or not isinstance(role, str)
            or ("task" in payload and not isinstance(payload["task"], str))):
        return 400, {"ok": False,
                     "error": "expected an agent name, a role string and an optional task string"}
    try:
        agent = lookup_agent(name)
        if not agent or agent.get("category") == "retired" or agent.get("program") == "peer-mail":
            return 404, {"ok": False, "error": "agent_not_found"}
        annotation = {"role": role}
        if "task" in payload:
            annotation["task"] = payload["task"]
        result = _write_annotation(agent["name"], **annotation)
    except (OSError, sqlite3.Error, RuntimeError):
        return 503, {"ok": False, "error": "annotation_unavailable"}
    if not result["ok"]:
        return 400, result
    if isinstance(result.get("annot"), dict):
        # The role endpoint always reports the task slot. An empty string means
        # the caller cleared it; the cockpit uses that to redraw the field.
        result["annot"].setdefault("task", "")
    return 200, result


def _graph_health(g: dict) -> dict:
    return {
        **({"error": g["error"]} if "error" in g else {}),
        "timestamp_diagnostics": g.get(
            "timestamp_diagnostics", {"invalid_count": 0, "fields": {}}
        ),
        "degraded": bool(g.get("degraded")),
    }


def _graph_running_bridges(nodes: list[dict], profiles: dict[str, list[dict]]) -> dict[str, _RunningPersistentBridge]:
    running_bridges = _running_persistent_bridges(profiles)
    return {n["name"]: bridge for n in nodes
            if (bridge := running_bridges.get(n["name"])) is not None and n.get("_mail_agent_id") == bridge.agent_id}


def _graph_keep(nodes: list[dict], days: float, show_all: bool,
                running_bridges: dict[str, _RunningPersistentBridge]):
    """Which nodes a graph view shows: all of them, or the running and recent.

    Returns (keep, mx, sessions, codex_apps, process_tree) so the full payload
    can reuse the tmux/process snapshot it was decided from."""
    mx = max((n["last_active"] for n in nodes if n["last_active"]), default=0)
    win = days * 86400
    sessions = _display_tmux_state()  # name -> {attached, cmd, title, activity, ...}
    codex_apps = _codex_app_runtimes()
    programs = {n["name"]: (n.get("program") or "") for n in nodes}
    process_tree = (
        _process_tree_snapshot()
        if running_bridges.keys() & sessions.keys()
        or any(_supports_agent_process_liveness(program) for program in programs.values())
        else None
    )
    if show_all:
        keep = {n["name"] for n in nodes}
    else:
        # Running agents stay visible past the activity cutoff. A bridge in
        # tmux must be in the active pane's process tree.
        running_set = set(_persistent_bridges_for_display(running_bridges, sessions, process_tree))
        for nm, s in sessions.items():
            t = (s.get("title") or "").strip()
            running = s["cmd"] in ("node", "claude") or bool(
                t and _is_activity_glyph(t[:1])
            )
            program = programs.get(nm, "")
            agent_alive = _agent_process_alive(s.get("pane_pid"), process_tree, program)
            if agent_alive is not None:
                running = agent_alive
            elif program in harness_runtime.HARNESSES:
                running = False
            elif program.startswith("codex") and not running:
                running = True
            if running:
                running_set.add(nm)
        retired_names = {n["name"] for n in nodes if n.get("retired")}
        for nm, rec in codex_apps.items():
            if nm not in retired_names and _codex_app_live(rec)["running"]:
                running_set.add(nm)
        # running な agent は window bypass、それ以外は last_active でフィルタ。
        keep = {
            n["name"]
            for n in nodes
            if n["name"] in running_set or
               (n["last_active"] and (mx - n["last_active"]) <= win)
        }
    return keep, mx, sessions, codex_apps, process_tree


def _graph_response(days: float, show_all: bool, spawn_only: bool) -> dict:
    """The /api/graph body. spawn_only computes nothing per row."""
    try:
        with _display_observation_scope():
            if spawn_only:
                payload = {"nodes": [], "edges": [], "spawn_only": True,
                           **graph_spawn_payload(days, show_all)}
            else:
                payload = graph_payload(days, show_all)
    except _GraphMailScopeUnavailable:
        raise
    except Exception as e:  # noqa: BLE001
        payload = {"nodes": [], "edges": [], "spawn": [],
                   "error": f"{type(e).__name__}: {e}",
                   "timestamp_diagnostics": {
                       "invalid_count": 0, "fields": {},
                   },
                   "degraded": True,
                   **({"spawn_only": True} if spawn_only else {})}
    payload["ts"] = int(time.time())
    return payload


def graph_spawn_payload(days: float, show_all: bool) -> dict:
    """Only the parent/child lineage, for `spawn_only` callers (the cockpit).

    The cockpit polls this every 6 s. It never needed the per-row resume
    capability, Mail fields or runtime reads of the full payload, which cost
    one or two SQLite connections per row (AUDIT 2026-10-01)."""
    g = _raw_graph(lineage_only=True)
    nodes = g.get("nodes", [])
    if show_all:
        keep = {n["name"] for n in nodes}
    elif not nodes:
        keep = set()
    else:
        running_bridges = _graph_running_bridges(nodes, _persistent_profiles())
        keep = _graph_keep(nodes, days, show_all, running_bridges)[0]
    graph_scope = (
        {"scope_mode": "instance", "mail_instance_id": g["mail_instance_id"]}
        if _INSTANCE_SCOPE is not None and isinstance(g.get("mail_instance_id"), str) and not g.get("error")
        else {}
    )
    return {
        "spawn": [s for s in g.get("spawn", []) if s["source"] in keep and s["target"] in keep],
        **_graph_health(g),
        **graph_scope,
    }


@_with_registration_batch
def graph_payload(days: float, show_all: bool) -> dict:
    """recency で間引いた {nodes, edges, spawn} + tmux ライブ状態。

    graph_data normalizes both Rust INTEGER microseconds and legacy ISO TEXT
    to UTC epoch seconds before this recency filter runs."""
    g = _raw_graph()
    graph_health = _graph_health(g)
    graph_scope = (
        {"scope_mode": "instance", "mail_instance_id": g["mail_instance_id"]}
        if _INSTANCE_SCOPE is not None and isinstance(g.get("mail_instance_id"), str) and not g.get("error")
        else {}
    )
    nodes = g.get("nodes", [])
    local_candidates = list(_unregistered_legacy_children(_project_key(), {n["name"] for n in nodes}))
    if not nodes and not local_candidates:
        return {"nodes": [], "edges": [], "spawn": [], "total": 0, **graph_health, **graph_scope}
    persistent_profiles = _persistent_profiles()
    running_bridges = _graph_running_bridges(nodes, persistent_profiles)
    keep, mx, sessions, codex_apps, process_tree = _graph_keep(nodes, days, show_all, running_bridges)
    running_bridges = _persistent_bridges_for_display(running_bridges, sessions, process_tree)
    profile_display = {name: _persistent_profile_display(profiles, bridge_running=name in running_bridges)
                       for name, profiles in persistent_profiles.items()}
    now_real = int(time.time())
    claude_index = None

    def bound_context(name, program, session):
        nonlocal claude_index
        index = None
        if program in _CODEX_PROGRAMS and _INSTANCE_SCOPE is None:
            index = _batched_registrations()
            if index is None:
                return {}
        registration = _resume_registration(name, {program})
        if registration is None:
            return {}
        if program in {"claude", "claude-code"} and claude_index is None:
            claude_index = claude_history.ReceiptIndex(SESSION_INDEX_DIR)
        row = {"name": name, "program": program, "running": True, "created": session.get("created")}
        if _INSTANCE_SCOPE is not None:
            binding = _instance_pane_binding(row, session, registration["agent_id"],
                                             now=now_real, claude_index=claude_index)
        else:
            binding = _history_binding_fields(row, now=now_real, claude_index=claude_index,
                                              session_state=session)
        if not binding or binding.get("history_binding") != "bound":
            return {}
        row.update(binding)
        if (index is not None and name in index.project_by_name and index.project_by_name[name] is None
                and not _codex_pane_launch_matches(name, session, registration)):
            return {}
        provenance = _card_codex_provenance(row, session, registration) if program in _CODEX_PROGRAMS else {}
        return _session_context_fields(row, session, registration, provenance)

    def live(name: str, program: str | None = None) -> dict:
        s = sessions.get(name)
        bridge_running = name in running_bridges
        if not s:
            if program == "codex-app" and (rec := codex_apps.get(name)):
                app = _codex_app_live(rec)
                if app["running"] or not bridge_running:
                    return app
            if bridge_running:
                return {"present": True, "running": True, "attached": False,
                        "live": "", "state": "run", "sig": 0.0, "terminal": False}
            return {"present": False, "running": False, "attached": False,
                    "live": "", "state": "gone", "sig": 0.0}
        t = (s.get("title") or "").strip()
        running = s["cmd"] in ("node", "claude") or (
            bool(t) and _is_activity_glyph(t[:1])
        )
        agent_alive = True if bridge_running else _agent_process_alive(s.get("pane_pid"), process_tree, program)
        if agent_alive is not None:
            running = agent_alive
        elif program in harness_runtime.HARNESSES:
            running = False
        elif program and program.startswith("codex") and not running:
            running = True
        live_txt = ""
        if t and t not in (s.get("cmd", ""), name) and not t.startswith("/"):
            live_txt = t
        # 生存シグナル sig: tmux session_activity の新しさ＝実際に作業して
        # いるかの近似。ORRERY Mail のメッセージ数(act)は作業量と無関係なので
        # 脈拍駆動には使わない（CalmKepler レビュー P1 指摘）
        delta = max(0, now_real - int(s.get("activity") or 0))
        sig = max(0.0, min(1.0, 1.0 - delta / 480.0))
        # graph ノードは全て ORRERY Mail 登録済。present だが claude 非稼働
        # = exit 済でセッションだけ残った husk → idle ではなく finished
        # HP(ctx 残量) + 動作状態は running のみ取得
        rt = _roster_runtime(name, s, program, {}) if running else {}
        provider = agent_card.HARNESS_KIND.get(program)
        phase = rt.get("_reader_compaction")
        context = (
            bound_context(name, program, s)
            if running and provider in {"claude", "codex"} and (not phase or phase[0] != provider)
            else {}
        )
        return {
            "present": True,
            "running": running,
            "attached": s.get("attached", False),
            "live": live_txt,
            "state": ("unknown" if program in harness_runtime.HARNESSES and agent_alive is None
                      else "run" if running else "finished"),
            "sig": round(sig, 3) if running else 0.0,
            "ctx_used": context.get("ctx_used", rt.get("ctx_used")),
            "act_state": rt.get("act_state"),
            "provider_stall": _provider_stall_view(name, s) if running else None,
            "ctx_window": context.get("ctx_window", rt.get("ctx_window")),
            "work_disp": rt.get("work_disp"),    # work 中の経過（live）
            "work_secs": rt.get("work_secs"),
            "last_disp": rt.get("last_disp"),    # wait 中の直前ターン尺
            "pane_model": _pane_model_for(rt.get("pane_model"), program),
        }

    didx = _deliverables_index()  # {agent: [...]}（60秒キャッシュ）
    annots = _annotations()       # {agent: {role, group, task?}}（mtime キャッシュ）
    substitutions = _name_substitutions()  # {registered: requested}
    fn = [
        {**{k: v for k, v in n.items() if k != "_mail_agent_id"},
         "rel": _rel(n["last_active"], mx) if n["last_active"] else "—",
         "deliv": len(didx.get(n["name"], [])),
         "annot": annots.get(n["name"]),
         # 要求した名前が通らず別名で登録された場合のみ非空。肖像が出ない
         # 理由をここで名指しする（顔の不在から察させない）。
         "requested_name": substitutions.get(n["name"], ""),
         "profile_provider": profile_display.get(n["name"], {}).get("profile_provider", ""),
         "parentless": profile_display.get(n["name"], {}).get("parentless"),
         "lifecycle": profile_display.get(n["name"], {}).get("lifecycle", "unknown"),
         "interaction": profile_display.get(n["name"], {}).get("interaction", "unknown"),
         **(lv := live(n["name"], n.get("program"))),
         # 窓: 稼働中のセッションを優先し、モデル文字列で補完
         "ctx_window": (lv.get("ctx_window") if n.get("program") in harness_runtime.HARNESSES
                        else lv.get("ctx_window") or _ctx_window(n.get("model"))),
         **_agent_model_fields(lv.get("pane_model"), n.get("model"), n.get("program"),
                               registered_display=_display_gpt_model(n.get("model")) or n.get("model"))}
        for n in nodes
        if n["name"] in keep
    ]
    for row in fn:
        row.update(harness_runtime.metadata(RUNTIME_DIR, row["name"], row.get("program")))
        category = (
            "retired"
            if row.get("retired")
            else (row.get("state") or ("run" if row.get("running") else "gone"))
        )
        row["resume_capability"] = _resume_capability_for_row(
            row["name"], row.get("program") or "", category=category
        )
        sink_provider = _EVENT_SINK_PROVIDERS.get(row.get("program"))
        if sink_provider is not None:
            row["provider"] = sink_provider
            row["resume_capability"] = "unsupported_provider"
            if row.get("running") is True:
                row.update(effort_unavailable="unsupported", terminal=False,
                           observation={"state": "observed", "reason": None})
        row.update(_claude_row_mail_fields(row, category=category, session_state=sessions.get(row["name"], {})))
    cutoff = None if show_all else (mx or now_real) - days * 86400
    local_children = [(name, stamp) for name, stamp in local_candidates
                      if name not in sessions and name not in codex_apps and (cutoff is None or stamp > cutoff)]
    fn.extend(dict(id=name, name=name, program="", model="", provider="", present=False,
                   running=False, attached=False, retired=False, state="gone",
                   last_active=last_active, rel=_rel(last_active, mx or now_real),
                   display_only=True, resume_capability="legacy_state_incomplete")
              for name, last_active in local_children)
    fe = [
        e
        for e in g.get("edges", [])
        if e["source"] in keep and e["target"] in keep
    ]
    fs = [
        s
        for s in g.get("spawn", [])
        if s["source"] in keep and s["target"] in keep
    ]
    return {
        "nodes": fn,
        "edges": fe,
        "spawn": fs,
        "total": len(nodes) + len(local_children),
        "shown": len(fn),
        **graph_health,
        **graph_scope,
    }


# --------------------------------------------------------------------------- #
# Jump
# --------------------------------------------------------------------------- #
# Ghostty 自身の Scripting Suite を使う(System Events 非依存 = launchd でも可)。
# OSC2 でセットした端末タイトル(= セッション名)を持つ terminal を探して focus。
FOCUS_OSA = """
on run argv
  set tgt to item 1 of argv
  tell application "Ghostty"
    activate
    repeat with w in windows
      repeat with t in tabs of w
        repeat with trm in terminals of t
          try
            if (name of trm) contains tgt then
              focus trm
              return "raised"
            end if
          end try
        end repeat
      end repeat
    end repeat
  end tell
  return "activated"
end run
"""


_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]+")


def _valid(session: str) -> bool:
    return bool(session) and _NAME_RE.fullmatch(session) is not None


def _has_session(session: str) -> bool:
    # The tmux consumer refuses has-session on a missing target
    # (TMUX_TARGET_UNAVAILABLE) instead of answering "no", so read absence
    # from the session list and ask has-session only for a listed name.
    listed = _tmux_run(['list-sessions', '-F', '#{session_name}'], capture_output=True, text=True)
    if listed.returncode == 0 and session not in (listed.stdout or "").splitlines():
        return False
    return _tmux_run(['has-session', '-t', f'={session}'], capture_output=True).returncode == 0


ITERM_OSA = """
on run argv
  set cmd to item 1 of argv
  tell application "iTerm2"
    activate
    create window with default profile command cmd
  end tell
end run
"""


TERMINAL_OSA = """
on run argv
  set cmd to item 1 of argv
  tell application "Terminal"
    activate
    do script cmd
  end tell
end run
"""


def _mac_app_exists(app_name: str) -> bool:
    return (
        os.path.isdir(os.path.join("/Applications", app_name))
        or os.path.isdir(os.path.expanduser(f"~/Applications/{app_name}"))
    )


def _is_wsl() -> bool:
    """True inside a WSL distro (kernel string carries 'microsoft')."""
    if sys.platform != "linux":
        return False
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as fh:
            return "microsoft" in fh.read().lower()
    except OSError:
        return False


def _wsl_distro() -> str:
    if distro := os.environ.get("WSL_DISTRO_NAME", "").strip():
        return distro
    return _wsl_anchor_module().distro_name() if _is_wsl() else ""


def _auto_terminal() -> str:
    if sys.platform != "darwin":
        # WSL2: Windows Terminal is reachable through interop as wt.exe, and a
        # new tab running `wsl.exe -d <distro> --exec tmux attach` is the
        # click-to-jump equivalent of a Ghostty window (2026-09-07).
        if _is_wsl() and _wsl_distro() and shutil.which("wt.exe"):
            return "wt"
        return "none"
    if _mac_app_exists("Ghostty.app") or shutil.which("ghostty"):
        return "ghostty"
    if _mac_app_exists("iTerm.app") or _mac_app_exists("iTerm2.app"):
        return "iterm"
    if _mac_app_exists("Terminal.app") or os.path.isdir(
        "/System/Applications/Utilities/Terminal.app"
    ):
        return "terminal"
    return "none"


def _terminal_adapter() -> str:
    if TERMINAL_SETTING in ("", "auto"):
        return _auto_terminal()
    if TERMINAL_SETTING in ("ghostty", "iterm", "terminal", "wt", "none"):
        return TERMINAL_SETTING
    return "none"


def _terminal_unsupported() -> dict:
    return {
        "ok": False,
        "error": "terminal jump unsupported; set AGENTSTACK_TERMINAL=ghostty, iterm, terminal, wt (WSL2), or none",
    }


def _zsh_safe_quote(a: str) -> str:
    """shlex.quote + zsh の先頭展開対策。

    shlex.quote は `=` と `~` を「安全」扱いして裸で返すが、zsh は
    先頭 `=` を EQUALS 展開(`=cmd` → コマンドのパス)、先頭 `~` を
    チルダ展開する。tmux の完全一致ターゲット `=SwiftBohr` をそのまま
    `do script`(Terminal/iTerm は zsh で実行)へ渡すと
    `zsh: SwiftBohr not found` になる。先頭がこれらの文字なら強制クオート。
    """
    s = shlex.quote(a)
    if s == a and a[:1] in ("=", "~"):
        s = "'" + a.replace("'", "'\\''") + "'"
    return s


def _shell_join(argv: list[str]) -> str:
    return " ".join(_zsh_safe_quote(a) for a in argv)


def _write_wt_launcher(tmux_args: list[str], title: str) -> str:
    """One-shot launcher script for the wt adapter (see there).

    Lives under the runtime dir, named after the session so a re-launch
    overwrites rather than accumulates; removes itself once tmux has exec'd.
    """
    d = os.path.join(RUNTIME_DIR, "wt-launch")
    os.makedirs(d, exist_ok=True)
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", title) or "session"
    path = os.path.join(d, f"{safe}.sh")
    body = (
        "#!/bin/bash\n"
        f"rm -f {shlex.quote(path)}\n"
        f"exec env -u TMUX -u TMUX_PANE {shlex.join(tmux_args)}\n"
    )
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.chmod(tmp, 0o700)
    os.replace(tmp, path)
    return path


def _legacy_terminal_argv(tmux_args: list[str]) -> list[str]:
    """Admit now and re-admit inside the actual terminal child."""
    if not tmux_args or tmux_args[0] != 'tmux':
        return tmux_args
    consumer = _legacy_tmux_consumer()
    if consumer is None:
        return tmux_args
    consumer.admitted_argv(tmux_args[1:])
    helper = Path(HOOKS_DIR).parent / 'bin/lib/runtime_tmux_consumer.py'
    transport = consumer.transport
    fixed = ['env', 'AGENTSTACK_HOME='+str(consumer.home)]
    if transport.identity is not None:
        fixed.append('TMUX='+str(transport.path)+','+str(transport.server_pid)+',0')
    else:
        fixed = ['env', '-u', 'TMUX', 'AGENTSTACK_HOME='+str(consumer.home), 'TMUX_TMPDIR='+str(transport.path.parent.parent)]
    return [*fixed, sys.executable, str(helper), *tmux_args[1:]]


def _open_terminal_tmux(tmux_args: list[str], title: str) -> dict:
    adapter = _terminal_adapter()
    if adapter == "none":return _terminal_unsupported()
    try:
        argv = _legacy_terminal_argv(tmux_args)
        tmux_args = ["env", "-u", "NO_COLOR", *argv] if tmux_args[:2] == ["tmux", "new-session"] else argv
        if adapter == "ghostty":
            cmd = [
                "env", "-u", "TMUX", "-u", "TMUX_PANE",
                "open", "-na", "Ghostty.app", "--args",
                f"--title={title}", "-e",
            ] + tmux_args
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        elif adapter == "wt":
            # Windows Terminal, new tab in the current window (-w 0), running
            # the tmux command back inside this distro. The argv is written to
            # a launcher script first: wt.exe's own CLI splits on `;` and the
            # WSL interop re-quotes every argument, so a resume line such as
            # `export A=..; exec claude --resume ..` came apart in transit
            # ("The system cannot find the file specified", 2026-09-07). The
            # script path has no spaces or quotes, so nothing on the Windows
            # side has anything to reinterpret.
            script = _write_wt_launcher(tmux_args, title)
            cmd = [
                "wt.exe", "-w", "0", "new-tab", "--title", title,
                "wsl.exe", "-d", _wsl_distro(), "--exec", "bash", script,
            ]
            anchor = _wsl_anchor_module()
            env = anchor.interop_env()
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=8, env=env)
            except (OSError, subprocess.TimeoutExpired):
                anchor.invalidate_interop(env.get("WSL_INTEROP", ""))
                raise
            if r.returncode != 0:
                anchor.invalidate_interop(env.get("WSL_INTEROP", ""))
        else:
            shell_cmd = _shell_join(
                ["env", "-u", "TMUX", "-u", "TMUX_PANE"] + tmux_args
            )
            osa = ITERM_OSA if adapter == "iterm" else TERMINAL_OSA
            r = subprocess.run(
                ["osascript", "-e", osa, shell_cmd],
                capture_output=True, text=True, timeout=8,
            )
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()
            return {"ok": False, "error": msg or f"{adapter} launch failed"}
        return {"ok": True, "adapter": adapter}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{adapter} launch failed: {e}"}


def _resume_opens_terminal(open_terminal: bool | None = None) -> bool:
    return open_terminal if open_terminal is not None else _env_text("AGENTSTACK_AUTO_OPEN_CHILD", "1") != "0"


def _launch_resume_tmux(tmux_args: list[str], title: str, open_terminal: bool | None = None) -> dict:
    if _resume_opens_terminal(open_terminal):
        return _open_terminal_tmux(tmux_args, title=title)
    # -A would attach to an existing session and block the HTTP request.
    detached = ["-d" if arg == "-A" else arg for arg in tmux_args]
    try:
        if detached and detached[0]=='tmux':
            result = _tmux_run(detached[1:],capture_output=True,text=True,timeout=8)
        else:
            result = subprocess.run(["env", "-u", "TMUX", "-u", "TMUX_PANE", *detached],
                                    capture_output=True,text=True,timeout=8)
    except Exception as exc:
        return {"ok": False, "error": f"detached tmux launch failed: {exc}"}
    if result.returncode:
        return {"ok": False, "error": (result.stderr or result.stdout or "detached tmux launch failed").strip()}
    result_fields = {"ok": True, "adapter": "detached"}
    if "-P" in tmux_args:
        result_fields["tmux_identity"] = (result.stdout or "").strip()
    return result_fields


def _launch_claude_resume_tmux(tmux_args: list[str], title: str,
                             open_terminal: bool | None, replace_husk: bool, *,
                             conversation: tuple[dict, str, str] | None = None,
                             include_identity: bool = False, expected_husk: str | None = None) -> dict:
    """Prepare a gated replacement, preserving the old shell until startup commits."""
    generation = secrets.token_hex(12)
    staging = f"{title}.resume-{generation}"
    backup = f"{title}.husk-{generation}"
    channel = f"agentstack-resume-{generation}"
    old_id = new_id = None
    old_renamed = False
    creation_attempted = False
    control_env = {key: value for key, value in os.environ.items() if key not in {"TMUX", "TMUX_PANE"}}

    def tmux(*args):
        result = _tmux_run([*args], capture_output=True, text=True, timeout=8, env=control_env)
        if result.returncode:
            raise RuntimeError("tmux resume preparation failed")
        return result.stdout.strip()

    try:
        if replace_husk:
            listing = tmux("list-sessions", "-F", "#{session_name}\t#{session_id}")
            old_id = next((row.split("\t", 1)[1] for row in listing.splitlines()
                           if row.startswith(title + "\t")), None)
            if old_id is None or not re.fullmatch(r"\$\d+", old_id):
                raise RuntimeError("Existing Claude shell could not be identified")
            if expected_husk is not None and old_id != expected_husk.split("|", 1)[0]:
                raise RuntimeError("The original terminal changed before resume")
        staged = list(tmux_args)
        staged[staged.index("-s") + 1] = staging
        staged = ["-d" if arg == "-A" else arg for arg in staged]
        launch_format = "#{session_id}"
        if conversation is not None or include_identity:
            launch_format += "|#{session_created}|#{pid}"
        staged[2:2] = ["-P", "-F", launch_format]
        wait_bin = shlex.quote(shutil.which("tmux") or "tmux")
        staged[-1] = (f"unset NO_COLOR; {wait_bin} wait-for {shlex.quote(channel)} || exit $?; "
                      "unset AGENTSTACK_AUTO_OPEN_CHILD; " + staged[-1])
        creation_attempted = True
        result = subprocess.run(["env", "-u", "TMUX", "-u", "TMUX_PANE", "-u", "NO_COLOR", *staged],
                                capture_output=True, text=True, timeout=8)
        if result.returncode:
            raise RuntimeError("Detached Claude tmux preparation failed")
        new_id = result.stdout.strip()
        if conversation is not None or include_identity:
            new_id, *launch_fields = new_id.split("|")
        if not re.fullmatch(r"\$\d+", new_id):
            # A successful creation has a unique name even if its receipt is malformed.
            new_id = f"={staging}"
            raise RuntimeError("New Claude session could not be identified")
        if conversation is not None or include_identity:
            if len(launch_fields) != 2 or not all(_to_int(value) > 0 for value in launch_fields):
                raise RuntimeError("New Claude session creation could not be verified")
        if conversation is not None:
            created, tmux_pid = map(int, launch_fields)
            receipt = claude_history.conversation_resume_receipt(
                *conversation, tmux_id=new_id, created=created, tmux_pid=tmux_pid)
            tmux("set-option", "-t", new_id, claude_history.CONVERSATION_RESUME_OPTION, receipt)
        adapter = "detached"
        if _resume_opens_terminal(open_terminal):
            opened = _open_terminal_tmux(["tmux", "attach-session", "-t", new_id], title=title)
            if not opened.get("ok"):
                raise RuntimeError("Claude terminal window could not be opened")
            adapter = opened.get("adapter")
        if old_id is not None:
            if expected_husk is not None and (
                    _permission_stopped_terminal(title, tmux_state()) != expected_husk
                    or tmux("display-message", "-t", old_id, "-p",
                            "#{session_id}|#{session_created}|#{pid}") != expected_husk):
                raise RuntimeError("The original terminal changed before resume")
            tmux("rename-session", "-t", old_id, backup)
            old_renamed = True
        tmux("rename-session", "-t", new_id, title)
        tmux("wait-for", "-S", channel)
    except Exception as exc:
        errors = []
        if new_id is not None:
            try:
                tmux("kill-session", "-t", new_id)
            except Exception:
                errors.append("Prepared Claude session could not be removed")
        elif creation_attempted:
            # The tmux request can time out after creating the gated session.
            # Its unique name is safe to clean even when no receipt was returned.
            try:
                _tmux_run(['kill-session', '-t', f'={staging}'], capture_output=True, text=True, timeout=8, env=control_env)
            except Exception:
                errors.append("Prepared Claude session cleanup could not be confirmed")
        if old_renamed:
            try:
                tmux("rename-session", "-t", old_id, title)
            except Exception:
                errors.append(f"Original shell remains in {backup}; its name could not be restored")
        answer = {"ok": False, "error": str(exc)}
        if errors:
            answer["rollback_errors"] = errors
        return answer
    # Startup is now committed. Failure to dispose the old shell must not
    # turn a running CLI into a reported failed launch or retire its identity.
    answer = {"ok": True, "adapter": adapter}
    if include_identity:
        answer["tmux_identity"] = "|".join([new_id, *launch_fields])
    if old_id is not None:
        try:
            tmux("kill-session", "-t", old_id)
        except Exception:
            answer["warning"] = f"Original shell retained in {backup}"
    return answer


def _focus_existing_terminal(session: str) -> bool:
    if _terminal_adapter() != "ghostty":
        return False
    try:
        r = subprocess.run(
            ["osascript", "-e", FOCUS_OSA, session],
            capture_output=True,
            text=True,
            timeout=8,
        )
        return (r.stdout or "").strip() == "raised"
    except Exception:
        return False


CLAUDE_PROJECTS = os.path.expanduser("~/.claude/projects")


@dataclass(frozen=True, eq=False)
class _ClaudeTranscriptInventory:
    versions: dict[str, tuple | None]
    revision: object = field(default_factory=object)

    def mtime(self, path):
        version = self.versions[path]
        if version is not None and len(version) == 2:
            version = version[1]  # Symlink target.
        if version is None:
            return 0
        seconds, nanos = divmod(version[3], 1_000_000_000)
        return seconds + nanos * 1e-9

    @functools.cached_property
    def newest(self):
        return tuple(sorted(self.versions, key=self.mtime, reverse=True))

    def search_windows(self, activity):
        inc, last = activity
        fallback = self.newest[:120]
        if not (inc or last):
            return (fallback,)
        lo = (inc or 0) - 21600
        hi = (last or 9_999_999_999) + 172800
        window = []
        for path in self.newest:
            stamp = self.mtime(path)
            if stamp < lo:
                break
            if stamp <= hi:
                window.append(path)
                if len(window) == 80:
                    break
        return (tuple(window), fallback)


@dataclass(frozen=True)
class _ClaudeNegativeSearch:
    revision: object
    activity: tuple[int, int]
    scores: dict[str, tuple[tuple | None, int]]


@dataclass(frozen=True)
class _ClaudeTranscriptResolution:
    catalog_key: tuple
    path: str | None
    version: tuple
    negative_search: _ClaudeNegativeSearch | None


_TPATH_CACHE_MAX = 2048
_TPATH_CACHE: OrderedDict[str, _ClaudeTranscriptResolution] = OrderedDict()
_TPATH_LOCK = threading.RLock()
_TPATH_GENERATION = 0
_CLAUDE_TRANSCRIPT_CATALOG_CACHE: dict = {
    "checked_at": 0.0,
    "root": "",
    "key": None,
}


def _clear_claude_transcript_reuse():
    global _TPATH_GENERATION
    with _TPATH_LOCK:
        _TPATH_GENERATION += 1
        _TPATH_CACHE.clear()
        # Transcript ownership gates access to history across display refreshes.
        _CLAUDE_CANDIDATE_INVENTORIES.invalidate()
        _CLAUDE_TRANSCRIPT_CATALOG_CACHE.update(checked_at=0.0, root="", key=None)
    with _RESUME_CAPABILITY_CACHE_LOCK:
        _RESUME_CAPABILITY_CACHE.clear()


def _remember_claude_transcript_resolution(session, resolution, generation):
    with _TPATH_LOCK:
        if generation != _TPATH_GENERATION:
            return
        _TPATH_CACHE[session] = resolution
        _TPATH_CACHE.move_to_end(session)
        if len(_TPATH_CACHE) > _TPATH_CACHE_MAX:
            _TPATH_CACHE.popitem(last=False)


def _claude_transcript_catalog_key(*, refresh: bool = False) -> tuple:
    """Cheap invalidation key for Claude transcript resolution results.

    Directory metadata tracks added, removed and renamed transcripts. File
    versions track edits to a known result and feed the lazy check for a
    confirmed negative search.
    """

    root = os.path.realpath(CLAUDE_PROJECTS)
    now = time.monotonic()
    cached = _CLAUDE_TRANSCRIPT_CATALOG_CACHE
    if (
        not refresh
        and cached["root"] == root
        and cached["key"] is not None
        and now - cached["checked_at"] < 1.0
    ):
        return cached["key"]
    root_version = file_version(root)
    if root_version is None:
        key = (root, None, ())
        cached.update(checked_at=now, root=root, key=key)
        return key
    projects = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                try:
                    if entry.is_dir():
                        projects.append((entry.path, _file_target_version(entry.path)))
                except OSError:
                    continue
    except OSError:
        key = (root, root_version, ())
        cached.update(checked_at=now, root=root, key=key)
        return key
    projects.sort()
    key = (root, root_version, tuple(projects))
    cached.update(checked_at=now, root=root, key=key)
    return key


def _heuristic_transcript_version(session, path):
    db = os.path.realpath(DB_PATH) if DB_PATH else ""
    db_version = _file_target_version(db)
    registration = _claude_registration(session) or {}
    scope = (_project_key(), getattr(_INSTANCE_SCOPE, "mail_instance_id", None), db,
             db_version[:2] if db_version else None, registration.get("agent_id"), registration.get("program"))
    return (scope, db_version, _file_target_version(db + "-wal") if db else None,
            _file_target_version(path))


def _store_claude_transcript_resolution(
    session: str, catalog_key: tuple, path: str | None, score: int, read_candidates,
    generation, *, search=None,
) -> str | None:
    version = _heuristic_transcript_version(session, path)
    if path is not None:
        if search is not None and search.scores[path][0] != version[-1]:
            path = None
        elif not _claim_transcript(path, session, score, exact=False, generation=generation):
            path = None
    if path is None:
        version = (*version[:-1], None)
        if search is None:
            search = _ClaudeNegativeSearch(read_candidates().revision, _agent_window(session), {})
    _remember_claude_transcript_resolution(
        session, _ClaudeTranscriptResolution(catalog_key, path, version, search if path is None else None),
        generation)
    # A full /api/jump verification must be visible on the next DECK/NETWORK
    # poll, rather than hidden behind the short cross-view capability cache.
    _invalidate_resume_capability_cache(session)
    return path


def _remember_exact_claude_transcript(session, path, generation):
    changed = False
    with _TPATH_LOCK:
        if generation == _TPATH_GENERATION:
            if _TPATH_OWNER.get(path) != (session, 1 << 30, True):
                _claim_transcript(path, session, 1 << 30, exact=True)
                changed = True
            if _TPATH_CACHE.pop(session, None) is not None:
                changed = True
    if changed:
        _invalidate_resume_capability_cache(session)


def _cached_claude_transcript_path(
    session: str, *, refresh_catalog: bool = False, catalog_key=None, cache_files=False,
    read_candidates=None, read_windows=None, read_scores=None,
) -> tuple[bool, str | None, tuple]:
    """Reuse verified history and refresh a stopped row's changed negative search."""

    with _TPATH_LOCK:
        generation = _TPATH_GENERATION
    if catalog_key is None:
        catalog_key = _claude_transcript_catalog_key(refresh=refresh_catalog)
    indexed = _indexed_transcript(session, cache_files=True) if cache_files else _indexed_transcript(session)
    if indexed:
        # An exact result is revalidated from the index every time. Keeping
        # it as a heuristic answer would resurrect a removed receipt.
        _remember_exact_claude_transcript(session, indexed, generation)
        return True, indexed, catalog_key
    with _TPATH_LOCK:
        hit = _TPATH_CACHE.get(session)
        if isinstance(hit, _ClaudeTranscriptResolution):
            _TPATH_CACHE.move_to_end(session)
    if isinstance(hit, _ClaudeTranscriptResolution):
        path = hit.path
        version = _heuristic_transcript_version(session, path)
        if path is None and hit.version[0] == version[0]:
            read_candidates = read_candidates or functools.cache(_claude_transcript_file_versions)
            inventory = read_candidates()
            previous = hit.negative_search
            if previous.revision is not inventory.revision or hit.version != version:
                if read_windows is None:
                    return False, None, catalog_key
                activity = previous.activity if hit.version == version else _agent_window(session)
                path, score, search = _scan_claude_transcript_candidates(
                    session, inventory, activity, read_windows(activity), previous=previous.scores,
                    read_scores=read_scores)
                if path is None:
                    _remember_claude_transcript_resolution(
                        session, _ClaudeTranscriptResolution(catalog_key, None, version, search), generation)
                else:
                    path = _store_claude_transcript_resolution(
                        session, catalog_key, path, score, read_candidates, generation, search=search)
                return True, path, catalog_key
        if (hit.catalog_key == catalog_key and hit.version == version
                and (path is None or os.path.isfile(path))):
            return True, path, catalog_key
    return False, None, catalog_key


_CLAUDE_OWNERSHIP_PREFIXES = tuple(
    (f'"{field}":{space}', weight)
    for field, weight in (("sender_name", 6), ("agent_name", 4))
    for space in (" ", "")
)


def _ownership_score(text: str, name: str) -> int:
    """text が name の「自分の transcript」である度合い。

    単純な `"name"` 出現数だと、他エージェントを多く語る巨大な
    オーケストレータ transcript(例: 親/事故対応セッション)が本人の
    小さな transcript を出現数で上回り誤判定する。そこで「その
    エージェントが“自分として”行動した痕跡」を強く重み付けする:
      - `"sender_name": "N"` … N が send_message した(=N の transcript)
      - `"agent_name": "N"`  … N が fetch_inbox/予約を自分で実行
    これらは他人の transcript にはほぼ出ない(他人は N の sender_name で
    送らない)。最後に素の `"N"` 出現を弱い加点として残す。
    """
    s = text.count(f'"{name}"')
    if not s:  # Every weighted match also contains the quoted name.
        return 0
    for prefix, weight in _CLAUDE_OWNERSHIP_PREFIXES:
        s += weight * text.count(f'{prefix}"{name}"')
    return s


def _read_claude_selfref_prefix(path):
    try:
        with open(path, encoding="utf-8", errors="ignore") as handle:
            return handle.read(3_000_000)
    except OSError:
        return None


_QUOTED_CLAUDE_NAME = re.compile(r'"(?=([A-Za-z0-9_.-]+)")')


def _claude_transcript_scores(path, version, names):
    text = _read_claude_selfref_prefix(path)
    if not text or _file_target_version(path) != version:
        return {}
    scores = defaultdict(int)
    next_quote = {}
    next_field = {}
    for match in _QUOTED_CLAUDE_NAME.finditer(text):
        name = match[1]
        if name not in names:
            continue
        start, end = match.start(), match.end(1) + 1
        # Match str.count's non-overlap rule independently for each literal.
        if start >= next_quote.get(name, 0):
            scores[name] += 1
            next_quote[name] = end
        for prefix, weight in _CLAUDE_OWNERSHIP_PREFIXES:
            key = (name, prefix)
            if start - len(prefix) >= next_field.get(key, 0) and text.endswith(prefix, 0, start):
                scores[name] += weight
                next_field[key] = end
    return scores


def _scan_selfref(files: list[str], name: str, cap: int, *, read_score=None) -> tuple[str | None, int]:
    """files(新しい順)を最大 cap 件、各 3MB まで読み、所有度スコア最大の
    (ファイル, スコア)を返す。スコア 0 なら (None, 0)。

    スコアも返すのは、別エージェントが同じファイルを主張したときに
    どちらが本人かを比べるため(下の _claim_transcript)。"""
    best, best_s = None, 0
    for f in files[:cap]:
        if read_score is None:
            transcript = _read_claude_selfref_prefix(f)
            sc = _ownership_score(transcript, name) if transcript else 0
        else:
            sc = read_score(f)
        if sc > best_s:
            best, best_s = f, sc
    return (best, best_s) if best_s > 0 else (None, 0)


# transcript path -> (agent name, score, exact)。
# 一本の transcript は一人のものである。この登録簿が無いと、子について
# 多く語る親の transcript が子の小さな transcript を出現数で上回り、
# 親子のカードに同じ履歴が出る(テスター報告 ⑯: 親子とも 66/66 で
# 同一 jsonl、内容は親のもの)。名前ごとに独立に解いていたので、
# 二人が同じ答えに到達しても誰も気づかなかった。
_TPATH_OWNER: dict[str, tuple[str, int, bool]] = {}


def _claim_transcript(path: str, name: str, score: int, *, exact: bool, generation=None) -> bool:
    """path を name のものとして主張する。通れば True。

    exact(登録時に焼いた session index)は常に勝ち、決して奪われない。
    ヒューリスティック同士は所有度スコアで比べ、弱いほうは諦める
    ——他人の履歴を出すくらいなら、何も出さないほうがよい。
    """
    with _TPATH_LOCK:
        if generation is not None and generation != _TPATH_GENERATION:
            return False
        held = _TPATH_OWNER.get(path)
        if held is not None and held[0] != name:
            held_name, held_score, held_exact = held
            if held_exact and not exact:
                return False
            if not exact and score <= held_score:
                return False
            # こちらの主張のほうが強い: 相手のキャッシュを捨てて奪う。
            _TPATH_CACHE.pop(held_name, None)
        _TPATH_OWNER[path] = (name, score, exact)
    return True


def _agent_window(name: str) -> tuple[int, int]:
    """ORRERY Mail DB から (inception_epoch, last_active_epoch)。不明は 0。"""
    if not os.path.exists(DB_PATH):
        return (0, 0)
    con = None
    try:
        con = _db()
        r = con.execute(
            "SELECT inception_ts, last_active_ts FROM agents "
            "WHERE name=? ORDER BY last_active_ts DESC LIMIT 1",
            (name,),
        ).fetchone()
        if r:
            return (_iso_to_epoch(r[0]), _iso_to_epoch(r[1]))
    except Exception:
        pass
    finally:
        if con is not None:
            con.close()
    return (0, 0)


def _all_transcripts() -> list[str]:
    out = []
    try:
        for d in os.scandir(CLAUDE_PROJECTS):
            if not d.is_dir():
                continue
            for f in os.scandir(d.path):
                if f.name.endswith(".jsonl"):
                    out.append(f.path)
    except OSError:
        pass
    return out


def _claude_transcript_file_versions():
    with _TPATH_LOCK:
        generation = _TPATH_GENERATION
    versions = {path: _file_target_version(path) for path in _all_transcripts()}
    root = os.path.realpath(CLAUDE_PROJECTS)
    with _TPATH_LOCK:
        if generation == _TPATH_GENERATION:
            return _CLAUDE_CANDIDATE_INVENTORIES.get(
                root, lambda: versions, lambda: _ClaudeTranscriptInventory(versions))
    return _ClaudeTranscriptInventory(versions)


def _scan_claude_transcript_candidates(session, inventory, activity, windows, *, previous=None, read_scores=None):
    """Score the current windows, reusing evidence for files already examined."""
    checked = {}
    previous = previous or {}

    def read_score(path):
        version = inventory.versions[path]
        known = checked.get(path) or previous.get(path)
        if known is not None and known[0] == version:
            score = known[1]
        elif version is None:
            score = 0
        elif read_scores is not None:
            score = read_scores(path, version).get(session, 0)
        else:
            text = _read_claude_selfref_prefix(path)
            score = _ownership_score(text, session) if text else 0
        checked[path] = (version, score)
        return score

    chosen, score = None, 0
    for window in windows:
        chosen, score = _scan_selfref(window, session, len(window), read_score=read_score)
        if chosen is not None:
            break
    return chosen, score, _ClaudeNegativeSearch(inventory.revision, activity, checked)


SESSION_INDEX_DIR = os.path.join(RUNTIME_DIR, "session_index")
CODEX_LAUNCH_DIR = os.path.join(RUNTIME_DIR, "codex_launches")
CODEX_BINDING_GRACE_SECONDS = 10.0


def _agent_id_for_name(name: str) -> int | None:
    """ORRERY Mail DB から name の最新 agent id を返す(無ければ None)。

    UNIQUE(project_id, name) なので 1 プロジェクト内では name→id は一意。
    プロジェクトをまたぐ同名は last_active 最新を採る。"""
    if (index := _batched_registrations()) is not None:
        return index.by_name.get(name)
    if not os.path.exists(DB_PATH):
        return None
    con = None
    try:
        con = _db()
        r = con.execute(
            "SELECT id FROM agents WHERE name=? "
            "ORDER BY last_active_ts DESC LIMIT 1",
            (name,),
        ).fetchone()
        return int(r[0]) if r else None
    except Exception:
        return None
    finally:
        if con is not None:
            con.close()


def _indexed_transcript(name: str, *, cache_files=False) -> str | None:
    """精密マップ(record-session-index.py が登録時に書く id→sessionId/
    transcript)から該当 transcript を引く。

    name→ORRERY Mail id→`~/.agentstack/runtime/session_index/<id>.json` の
    transcript_path を返す。これは selfref スコア+活動期間窓のヒューリス
    ティックと違い、登録時に焼いた exact な対応なので同名使い回し・
    last_active 固着のどちらにも左右されない。マップが無い(本フック導入前
    に登録された古いエージェント)・ファイルが消えている場合は None を返し、
    呼び出し側のヒューリスティックにフォールバックさせる。"""
    aid = _agent_id_for_name(name)
    if aid is None:
        return None
    o = _read_roster_history_json(os.path.join(SESSION_INDEX_DIR, f"{aid}.json"), cache_files=cache_files)
    # Only a record that says what it is may be exact authority. Records
    # written before the schema existed, and records made when one session
    # registered a different agent, both name a transcript belonging to
    # somebody else -- a parent's transcript once appeared on a child's card
    # this way. Falling back to the heuristic is better than showing the wrong
    # session with certainty.
    if not isinstance(o, dict) or o.get("schema_version") != 2 or o.get("binding_kind") != "self":
        return None
    if o.get("agent_name") != name:
        return None
    caller = o.get("registered_by")
    if not isinstance(caller, str) or (caller and caller != name):
        return None
    tp = o.get("transcript_path")
    if isinstance(tp, str) and tp.endswith(".jsonl") and os.path.isfile(tp):
        return claude_history.continuation_chain(
            tp, os.path.basename(tp)[:-6], agent_id=aid,
            index=lambda: claude_history.ReceiptIndex(SESSION_INDEX_DIR, roster=True))[-1][1]
    return None


def _transcript_path(session: str) -> str | None:
    """tmux セッション/エージェント名 → Claude transcript JSONL を特定。

    各 transcript には自分の名前が JSON 値 `"<name>"`(register/inbox/
    reservation/sender 等)として突出して多く現れる。これを使い:

    1) 稼働中: tmux ペインの cwd → projects ディレクトリ配下で自己参照
       最多の jsonl を選ぶ。
    2) 終了済み(tmux ペイン無し): ORRERY Mail の活動期間(inception〜
       last_active)で全 projects の jsonl を mtime 絞り込みし、自己参照
       最多の jsonl を選ぶ。データは DB/ディスクに残るので閲覧可能。

    結果は transcript のファイル情報と project directory の状態で再検証する。
    """
    with _TPATH_LOCK:
        generation = _TPATH_GENERATION
    read_candidates = functools.cache(_claude_transcript_file_versions)
    cached, cached_path, catalog_key = _cached_claude_transcript_path(
        session, refresh_catalog=True, read_candidates=read_candidates
    )
    if cached:
        return cached_path

    chosen: str | None = None
    chosen_score = 0

    # 1) 稼働中: tmux ペイン cwd 由来
    try:
        out = _tmux_run(['display-message', '-p', '-t', session, '#{pane_current_path}'],
                        capture_output=True, text=True, timeout=4)
        cwd = (out.stdout or "").strip() if out.returncode == 0 else ""
    except RuntimeError as exc:
        # The guarded transport can report a missing pane before tmux runs.
        if str(exc) != "TMUX_TARGET_UNAVAILABLE":
            raise
        cwd = ""
    if cwd:
        d = os.path.join(CLAUDE_PROJECTS, re.sub(r"[^A-Za-z0-9]", "-", cwd))
        if os.path.isdir(d):
            js = sorted(
                (os.path.join(d, f) for f in os.listdir(d)
                 if f.endswith(".jsonl")),
                key=os.path.getmtime, reverse=True,
            )
            if js:
                # 自己参照ヒット時のみ採用。0 件なら下の横断スキャンへ。
                # (cwd dir の最新へフォールバックしない: `claude --resume`
                #  を別 cwd から起動した等で cwd が transcript と不一致の
                #  場合、無関係エージェントの履歴を誤表示するため)
                chosen, chosen_score = _scan_selfref(js, session, 40)

    # 2) cwd で特定できない(終了済み / resume で cwd 不一致 等):
    #    全 projects 横断 + 活動期間 mtime 絞り込みで自己参照最多。
    #    窓内で 0 件なら全件にフォールバックする。last_active_ts が登録時
    #    から進まない(=登録だけして以後 ORRERY Mail を叩かず resume だけ
    #    された)エージェントは活動期間窓が狭すぎ実ファイル(mtime が窓の
    #    上限より新しい)を取りこぼすため(NobleHubble 事例)。窓優先で同名
    #    使い回しは正しく区別しつつ、窓ミス時だけ全件で救済する。
    search = None
    if chosen is None:
        inventory = read_candidates()
        activity = _agent_window(session)
        chosen, chosen_score, search = _scan_claude_transcript_candidates(
            session, inventory, activity, inventory.search_windows(activity))
    return _store_claude_transcript_resolution(
        session, catalog_key, chosen, chosen_score, read_candidates, generation, search=search)


ABS_CLAUDE = os.path.expanduser("~/.local/bin/claude")


def _login_shell() -> str:
    """Shell for `<shell> -lic <inner>` tmux launches.

    zsh when installed (macOS default), otherwise bash: a stock Ubuntu / WSL2
    has no zsh, and a hard-coded "zsh" made every resume fail there with
    nothing in the pane. AGENTSTACK_CHILD_SHELL overrides, matching
    spawn_child.sh.
    """
    override = os.environ.get("AGENTSTACK_CHILD_SHELL", "")
    if override and os.access(override, os.X_OK):
        return override
    return shutil.which("zsh") or shutil.which("bash") or "bash"


def _transcript_cwd_candidates(path: str):
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            for _ in range(60):  # 先頭付近に必ず出る
                line = f.readline()
                if not line:
                    break
                try:
                    o = json.loads(line)
                except ValueError:
                    continue
                c = o.get("cwd") if isinstance(o, dict) else None
                if isinstance(c, str):
                    yield c
    except OSError:
        pass


def _transcript_cwd(path: str) -> str | None:
    """transcript JSONL から元の cwd を抽出（各イベントに `cwd` フィールド）。"""
    with contextlib.closing(_transcript_cwd_candidates(path)) as candidates:
        return next((cwd for cwd in candidates if os.path.isdir(cwd)), None)


def _finished_claude_cwd(path, *, fs=None):
    def first_candidate():
        with contextlib.closing(_transcript_cwd_candidates(path)) as candidates:
            cwd = next(candidates, None)
        return cwd if cwd is not None and len(cwd) <= 65536 else None

    version = (fs.version_reader(lambda: fs.file_version(path, follow_symlinks=True),
                                 lambda: file_version(path, follow_symlinks=True))
               if fs is not None else lambda: file_version(path, follow_symlinks=True))
    cwd = _FINISHED_CLAUDE_CWDS.get(path, version, first_candidate)
    # A directory can disappear or be recreated without touching the transcript.
    is_dir = fs.isdir if fs is not None else os.path.isdir
    return cwd if cwd and is_dir(cwd) else _transcript_cwd(path)


def _agent_program(session: str) -> str:
    """ORRERY Mail から program 文字列を引く（codex 判定用）。

    register_agent の program は警告系で書き換わらず安定。空なら "" を返す。
    codex は "codex" / "codex-cli" の双方があるため startswith("codex") で判定。"""
    project_key = _project_key()
    if not project_key:
        return ""
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            row = con.execute(
                "SELECT a.program FROM agents a "
                "JOIN projects p ON a.project_id=p.id "
                "WHERE a.name=? AND p.human_key=? "
                "ORDER BY a.last_active_ts DESC LIMIT 1",
                (session, project_key),
            ).fetchone()
            return (row["program"] or "") if row else ""
    except sqlite3.Error:
        return ""


@functools.lru_cache(maxsize=4)
def _load_claude_chrome_policy(path, version):
    spec = importlib.util.spec_from_file_location("agentstack_claude_chrome_policy", path)
    if spec is None or spec.loader is None:
        return None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _claude_chrome_policy_module():
    """Load hooks/claude_chrome_policy.py, the one validator for launch records."""
    for path in (
        os.path.join(HOOKS_DIR, "claude_chrome_policy.py"),
        os.path.join(os.path.dirname(HERE), "hooks", "claude_chrome_policy.py"),
    ):
        version = file_version(path, follow_symlinks=True)
        if version and stat.S_ISREG(version[5]):
            module = _load_claude_chrome_policy(path, version)
            if module is not None:
                return module
    raise RuntimeError("claude_chrome_policy.py is unavailable")


def _claude_launch_sid(session: str, sid: str, transcript: str) -> str:
    """The id this conversation's launch record is filed under.

    A conversation Claude Code moved to a new id keeps the record of an earlier
    one; without this a resume would drop the recorded tool restrictions.
    """
    def filed(step):
        return os.path.lexists(os.path.join(RUNTIME_DIR, "child-agents", f"{session}.claude-launch.{step}.json"))

    if filed(sid):
        return sid
    return next((step for step in claude_history.conversation_ids(transcript, sid) if filed(step)), sid)


def _claude_child_chrome(session: str, sid: str) -> tuple[bool, str, str]:
    """Return (``--chrome`` requested, launch id, error) for one Claude resume.

    The launch id is returned whenever the conversation has a launch record,
    including one that records only a tools selection (version 3).

    Only the launch record bound to this conversation's session id decides;
    the transcript's text never does. The record is bound to the session, not
    only to the agent name, so a later launch under the same name cannot
    change what this conversation resumes with. No record means the
    conversation resumes unchanged (inherit). A record that exists but cannot
    be validated stops the resume."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session or ""):
        return False, "", ""
    directory = os.path.join(RUNTIME_DIR, "child-agents")
    path = os.path.join(directory, f"{session}.claude-launch.{sid}.json")
    if not os.path.lexists(path):
        return False, "", ""
    try:
        policy = _claude_chrome_policy_module()
        state = policy.session_record(directory, session, sid)
    except Exception as exc:  # noqa: BLE001 - any failure is fail-closed
        return False, "", f"Claude in Chrome launch record is invalid: {exc}"
    if state is None:
        return False, "", ""
    return state["claude_chrome"] is True, state["launch_id"], ""


def _claude_child_tools(session: str, sid: str) -> tuple[dict | None, str]:
    """Return (tools selection or None, error) from the same launch record.

    Only a version 3 record with base mail-only or tools returns a selection;
    the resume then rebuilds the same strict config and flags or stops."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session or ""):
        return None, ""
    directory = os.path.join(RUNTIME_DIR, "child-agents")
    if not os.path.lexists(os.path.join(directory, f"{session}.claude-launch.{sid}.json")):
        return None, ""
    try:
        state = _claude_chrome_policy_module().session_record(directory, session, sid)
        tools_module = _child_tools_module()
    except Exception as exc:  # noqa: BLE001 - any failure is fail-closed
        return None, f"Claude in Chrome launch record is invalid: {exc}"
    if state is None:
        return None, ""
    spec = tools_module.normalize(state["base"], state["tools"])
    if state.get("browser_disabled"):
        spec["browser_disabled"] = True
    return (spec if state["version"] == 4 or tools_module.restrictive(spec) else None), ""


def _claude_resume_tools(session: str, sid: str, cwd: str,
                         chrome: bool, *, read_settings=None) -> tuple[dict | None, dict | None, str]:
    """(selection, claude plan, error) for resuming one Claude conversation.

    Shared by do_resume and the resume forecast, so a row never says ready
    for a resume that the tools check would refuse."""
    spec, error = _claude_child_tools(session, sid)
    if error or spec is None:
        return None, None, error
    tools_module = _child_tools_module()
    try:
        plan = tools_module.claude_plan(
            spec, cwd=cwd, chrome=chrome, read_settings=read_settings,
            claude_json=_env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json"))
        if spec.get("browser_disabled") and "--no-chrome" not in plan["flags"]:
            plan["flags"].append("--no-chrome")
    except tools_module.ToolsError as exc:
        return spec, None, f"the tools this conversation was started with cannot be restored: {exc}"
    return spec, plan, ""


def _claude_resume_tools_capability(session: str, sid: str, transcript: str, *, read_settings=None) -> str | None:
    """The forecast's view of _claude_resume_tools: None or a reason code.

    Conversations without a launch record (almost every row) cost one lstat."""
    if not re.fullmatch(r"[A-Za-z0-9_-]+", session or ""):
        return None
    sid = _claude_launch_sid(session, sid, transcript)
    if not os.path.lexists(os.path.join(RUNTIME_DIR, "child-agents", f"{session}.claude-launch.{sid}.json")):
        return None
    chrome, _launch_id, chrome_error = _claude_child_chrome(session, sid)
    if chrome_error:
        return "config_unrestorable"
    spec, _plan, error = _claude_resume_tools(session, sid, _transcript_cwd(transcript) or "", chrome,
                                             read_settings=read_settings)
    if error:
        return "config_unrestorable"
    if spec is not None:
        try:
            if _claude_resume_material(session)[2] is None:
                return "config_unrestorable"
        except _ResumeCapabilityError as exc:
            return exc.code
    return None


def do_resume(session: str, *, open_terminal: bool | None = None, replace_husk: bool = False,
              conversation_tools: dict | None = None, expected_history_session_id: str | None = None,
              permission_husk: str | None = None, confirmed_resume: dict | None = None,
              confirmed_husk: str | None = None, launch_model: str | None = None) -> dict:
    """retire 済み / 過去セッションを tmux 再開する。

    Claude は `claude --resume <sid>`、Codex は `codex resume <sid>`。
    transcript ファイル名/メタ = sessionId、`cwd` = 元の作業ディレクトリ。
    Claude は detached tmux で CLI を待機させ、起動準備の成功後に解放する。
    セッション名はエージェント名に揃える(identity 整合)。

    ※ codex agent は ~/.claude/projects/ に自分の transcript を持たないため
      Claude 用 _transcript_path の selfref 探索だと「その名前を最も多く参照
      する別 agent(=子)の transcript」を誤マッチする(親 agent が子 agent の
      会話で復元される事故の実績あり)。program で先に分岐して回避する。"""
    program = _agent_program(session)
    confirmed_history = None
    if confirmed_resume is not None:
        if program != confirmed_resume["program"]:
            return _resume_target_changed()
        confirmed_history = confirmed_resume["history_session_id"]
    if permission_husk is not None:
        replace_husk = True
    if (expected_history_session_id is not None
            and program not in _CODEX_PROGRAMS | {"claude", "claude-code", "antigravity", *harness_runtime.HARNESSES}):
        return {"ok": False, "error": "The child's provider changed before resume"}
    if conversation_tools is not None and program not in {"claude", "claude-code"}:
        return {"ok": False, "error": "Claude resume prerequisites changed"}
    if program in harness_runtime.HARNESSES:
        return _do_resume_native(session, program, open_terminal=open_terminal, replace_husk=replace_husk,
                                 expected_history_session_id=expected_history_session_id,
                                 **({"confirmed_history": confirmed_history, "confirmed_husk": confirmed_husk}
                                    if confirmed_resume is not None else {}))
    if program.startswith("antigravity"):
        return _do_resume_gemini(session, open_terminal=open_terminal, replace_husk=replace_husk,
                                 expected_history_session_id=expected_history_session_id, permission_husk=permission_husk,
                                 **({"confirmed_history": confirmed_history} if confirmed_resume is not None else {}))
    if program == "codex-app" and session in _codex_app_runtimes():
        return _open_codex_app(session)
    if program.startswith("codex"):
        if confirmed_resume is not None:
            return _do_resume_codex(session, open_terminal=open_terminal, confirmed_history=confirmed_history,
                                    confirmed_husk=confirmed_husk)
        if expected_history_session_id is not None:
            return _do_resume_codex(session, open_terminal=open_terminal,
                                    expected_history_session_id=expected_history_session_id,
                                    **({"permission_husk": permission_husk} if permission_husk else {}))
        options = {"launch_model": launch_model} if launch_model else {}
        return _do_resume_codex(session, **options) if open_terminal is None else _do_resume_codex(
            session, open_terminal=open_terminal, **options)
    if not program.startswith("claude"):
        return {
            "ok": False,
            "error": "Agent provider is unconfirmed; transcript resume is unavailable",
        }
    if expected_history_session_id is not None or confirmed_history is not None:
        binding = _claude_history_binding(session)
        if (binding.get("history_binding") != "bound"
                or binding.get("history_session_id") != (expected_history_session_id or confirmed_history)):
            return _resume_target_changed() if confirmed_history else {"ok": False, "error": _PERMISSION_HISTORY_UNVERIFIED}
        path = binding["transcript_path"]
    else:
        path = _transcript_path(session)
    if not path:
        return {"ok": False,
                "error": f"'{session}' の会話ログが見つからず再開できません"}
    sid = os.path.basename(path)[:-6]  # 末尾 .jsonl を除去
    if (expected_history_session_id or confirmed_history) and sid != (expected_history_session_id or confirmed_history):
        return {"ok": False, "error": "The child's conversation changed before resume"}
    if not re.fullmatch(r"[0-9A-Fa-f-]{8,}", sid):
        return {"ok": False, "error": f"sessionId 不正: {sid}"}
    cwd = _transcript_cwd(path)
    if not cwd:
        return {"ok": False,
                "error": "元の作業ディレクトリ(cwd)を特定できず再開できません"}
    if not os.path.exists(ABS_CLAUDE):
        return {"ok": False, "error": "claude CLI が見つかりません"}
    try:
        _, conversation_reason = _claude_conversation_reason(session)
        if conversation_reason:
            if expected_history_session_id is not None:
                raise _ResumeCapabilityError("identity_mismatch", "The child's saved permissions are no longer available")
            return _launch_claude_conversation(session, sid, path, cwd, conversation_reason,
                                               open_terminal=open_terminal, replace_husk=replace_husk,
                                               tools=conversation_tools,
                                               **({"launch_model": launch_model} if launch_model else {}),
                                               **({"expected_husk": confirmed_husk} if confirmed_husk else {}))
        if conversation_tools is not None:
            raise _ResumeCapabilityError("identity_mismatch", "Claude resume prerequisites changed")
    except _ResumeCapabilityError as exc:
        return {"ok": False, "resume_capability": exc.code, "error": str(exc)}

    # Claude tmux is prepared detached; an optional terminal attaches afterward.
    #
    # 重要: claude を「単一文字列」で tmux に渡すと tmux は `/bin/sh -c`
    # で実行し ~/.zshrc を読まない → ~/.local/bin が PATH に入らず
    # ("Native installation ... not in your PATH") claude/フックが
    # 不安定化しクラッシュループした(2026-05-18 事故)。
    # 対策: `zsh -lic <inner>` を独立 argv で渡す。tmux は複数引数なら
    # execvp で直接起動するので sh 層が消え、ログイン対話 zsh が .zshrc
    # (24行目で ~/.local/bin を PATH へ追加) を source する。多重防御
    # として inner 先頭でも明示 export し、exec で claude にプロセス
    # 置換(余分なシェルを残さず tmux セッション名=エージェント名を維持)。
    # zshexit 事故(2026-05-18)は .zshrc 側で根治済み(真因は巨大 context
    # ではなく zshexit が Bash サブシェル exit 毎に tmux セッションを kill
    # していた事)。サイズに関わらず常に --resume で会話を完全復元する。
    # AGENT_NAME を export してから exec claude する。これがないと claude
    # 内部の register_agent で AGENT_NAME 環境変数が空となり、サーバーが
    # ランダム名を発番してしまう (2026-05-22 GreenOstwald 事例、
    # 2026-05-26 PinkGuericke 事例)。
    inner = (
        'export PATH="$HOME/.local/bin:$PATH"; '
        f'export AGENT_NAME={session}; '
        f'exec {shlex.quote(ABS_CLAUDE)} --resume {sid} -n {session}'
    )
    # A child started with --claude-chrome gets --chrome back on resume. Its
    # browser policy is repeated by session-start-reminder.sh from the same
    # launch record, so the resumed model re-checks the target browser.
    record_sid = _claude_launch_sid(session, sid, path)
    chrome, chrome_launch_id, chrome_error = _claude_child_chrome(session, record_sid)
    if chrome_error:
        return {"ok": False, "error": chrome_error}
    # A child started with base/tools is resumed with the same strict config
    # and flags, rebuilt from the launch record and the current user settings,
    # or not at all.
    tools_spec, tools_plan, tools_error = _claude_resume_tools(session, record_sid, cwd, chrome)
    if tools_error:
        return {"ok": False, "resume_capability": "config_unrestorable", "error": tools_error}
    if chrome or tools_spec is not None:
        # The launch id lets the SessionStart hook bind this session, and a
        # later /clear in it, to the same launch record.
        inner = (
            'export PATH="$HOME/.local/bin:$PATH"; '
            f'export AGENT_NAME={session}; '
            f'export AGENTSTACK_RUNTIME_DIR={shlex.quote(RUNTIME_DIR)}; '
            f'export AGENTSTACK_CLAUDE_LAUNCH_ID={shlex.quote(chrome_launch_id)}; '
            f'exec {shlex.quote(ABS_CLAUDE)} --resume {sid} -n {session}'
            + (' --chrome' if chrome else '')
        )
        if chrome and tools_plan is None:
            # Legacy Chrome records have no base/tools selection to rebuild.
            # Restore the launch's browser approvals without changing MCP scope.
            allowed = _child_tools_module().claude_chrome_allowed_tools()
            inner += ' --allowed-tools ' + shlex.quote(','.join(allowed))
    if launch_model:
        inner += f" --model {shlex.quote(launch_model)}"

    mail_was_retired = False
    mail_restore_attempted = False
    registration = None
    child_state = None
    legacy_generation = None
    resume_started = False
    try:
        registration, token, child_state = _claude_resume_material(session)
        if launch_model:
            registration = {**registration, "model": launch_model}
        legacy = child_state is not None and "_legacy_sha256" in child_state
        if child_state is not None:
            module = _child_resume_module()
        if legacy:
            # Authenticate an existing owned row before any migration writes.
            mail_was_retired = _register_claude_resume(session, registration, token, legacy=True)
            legacy_generation = secrets.token_hex(16)
            child_state = module.begin_legacy_claude_migration(
                pathlib.Path(RUNTIME_DIR), session, registration=registration, legacy=child_state,
                generation=legacy_generation, retention_days=_legacy_claude_retention_days(),
            )
            resume_started = True
        elif child_state is not None:
            module.begin_resume(
                pathlib.Path(RUNTIME_DIR), session, agent_id=registration["agent_id"],
                project_key=registration["project_key"], program=registration["program"],
            )
            resume_started = True
        if tools_plan is not None and child_state is None:
            raise _ResumeCapabilityError(
                "config_unrestorable",
                "this conversation was started with base/tools, and without its child "
                "state it would resume with all of the user's MCP servers")
        if child_state is not None:
            tools = _child_tools_module()
            # Action path: this creates a launch binding and must not reuse the
            # display cache even when a forecast warmed it.
            screen = tools.screen_definition(
                tools_spec or tools.normalize(), RUNTIME_DIR, registration["project_key"],
                session, secrets.token_hex(16), origin=f"http://127.0.0.1:{PORT}",
                mail_env=MAIL_ENV_PATH, allow_cached=False,
            )
            servers = dict((tools_plan or {}).get("servers", {}))
            if screen is not None:
                servers[tools.SCREEN_SERVER] = screen
            mcp_config = _write_claude_resume_mcp_config(
                session, registration, parent=child_state.get("parent_agent"),
                standalone=child_state.get("standalone") is True,
                servers=servers)
            if tools_plan is None and child_state.get("parent_agent"):
                # Default launches have no tools record. Rebuild their skill
                # overrides too. Legacy Chrome approvals were restored above.
                tools_plan = tools.claude_plan(tools.normalize(), cwd=cwd, chrome=False,
                                               claude_json=_env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json"))
            tool_flags = tools_plan["flags"] if tools_plan is not None else tools.claude_native_screen_flags()
            if child_state.get("parent_agent"):
                # Older launches with only claude-extras had no session record.
                # Only the extras bit is consulted here, never MCP permissions.
                tool_flags = tools.claude_child_flags(
                    tool_flags, tools_spec or child_state.get("spawn_tools") or {},
                    sandbox=_child_sandbox_mode() == "on", cwd=cwd)
            flags = "".join(" " + shlex.quote(flag) for flag in tool_flags)
            inner = inner.replace(" --resume ", f" --mcp-config {shlex.quote(mcp_config)} --strict-mcp-config{flags} --resume ", 1)
        if not legacy:
            if expected_history_session_id is not None:
                mail_was_retired = _register_claude_resume(session, registration, token, existing_owner=True)
            else:
                mail_was_retired = _register_claude_resume(session, registration, token)
        mail_restore_attempted = True
        _set_claude_mail_retired(session, registration, retired=False)
    except Exception as exc:
        result = {"ok": False, "error": "Claude resume state could not be restored",
                  "resume_capability": "config_unrestorable"}
        if isinstance(exc, _ResumeCapabilityError):
            result.update(error=str(exc), resume_capability=exc.code)
        if legacy_generation is not None or resume_started:
            _rollback_claude_resume_local(session, registration, legacy_generation=legacy_generation,
                                         resume_started=resume_started, result=result,
                                         restore_mail=mail_restore_attempted and mail_was_retired)
        if mail_restore_attempted and mail_was_retired and legacy_generation is None:
            _rollback_claude_mail(session, registration, result)
        return result
    resume_environment = {
        "AGENT_NAME": session, "AGENTSTACK_RESERVED_IDENTITY": "1", "CLAUDECODE": "1",
        "AGENTSTACK_MAIL_DISABLED": "0", "AGENTSTACK_MAIL_DISABLED_REASON": "",
        "AGENTSTACK_HOME": os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE),
        "AGENTSTACK_RUNTIME_DIR": RUNTIME_DIR, "AGENTSTACK_HOOKS_DIR": HOOKS_DIR,
        "AGENTSTACK_PROJECT_KEY": registration["project_key"],
        "AGENTSTACK_MCP_URL": _env_text("AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"),
        "AGENTSTACK_MAIL_ENV": MAIL_ENV_PATH,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": MAIL_HTTP_BEARER_MODE,
        "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": _env_text("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30"),
    }
    if os.environ.get("AGENTSTACK_PYTHON", "").strip():
        resume_environment["AGENTSTACK_PYTHON"] = os.environ["AGENTSTACK_PYTHON"]
    # The resumed session's SessionStart hook re-registers from the shell and
    # takes its model from here. Without it the registered model was replaced
    # by `claude-code`, or by a model the tmux server environment carried
    # (#144). Only this session-scoped name is set: AGENTSTACK_CLAUDE_MODEL is
    # the default for agents this session later launches.
    resume_environment["CLAUDE_CHILD_MODEL"] = registration.get("model") or "claude-code"
    if child_state is not None and agent_card.parent_name(child_state.get("parent_agent"), session):
        resume_environment["PARENT_AGENT"] = child_state["parent_agent"]
    if child_state is not None and chrome_launch_id:
        resume_environment["AGENTSTACK_CLAUDE_LAUNCH_ID"] = chrome_launch_id
    if child_state is not None and (generation := module.tools_change_generation()):
        resume_environment["AGENTSTACK_TOOLS_CHANGE_GENERATION"] = generation
    _resume_windows_interop(resume_environment, tools_spec, keep_interop=chrome)
    inner = ('unset CHILD_REGISTRATION_TOKEN PARENT_AGENT CLAUDE_CHILD_MCP_CONFIG AGENTSTACK_CLAUDE_LAUNCH_ID; '
             + "".join(f"export {key}={shlex.quote(value)}; " for key, value in resume_environment.items())
             + _resume_ego_shell_environment(tools_spec, keep_interop=chrome) + inner)
    cleanup = os.path.join(HOOKS_DIR, "cleanup-child-agent.sh")
    exit_warning = None
    if child_state is not None:
        inner = inner.replace(f"exec {shlex.quote(ABS_CLAUDE)}", shlex.quote(ABS_CLAUDE), 1)
        inner += (f'; CLAUDE_STATUS=$?; /bin/bash {shlex.quote(cleanup)}; '
                  'CLEANUP_STATUS=$?; [[ "$CLAUDE_STATUS" -ne 0 ]] && exit "$CLAUDE_STATUS"; '
                  'exit "$CLEANUP_STATUS"')
    elif mail_was_retired:
        # A token-only Claude has no child state, so the child cleanup above
        # never ran and the row this resume unretired stayed active after
        # exit (#143). Give back only the retirement; the token is kept.
        if os.path.isfile(cleanup):
            # Match the startup call: in instance scope the canonical key is
            # omitted, so Mail selects the instance instead of one retained
            # project's roster. An agent from another retired project would
            # otherwise pass startup and be refused at exit. The instance and
            # row are also passed for exit-side verification: the same URL can
            # later serve another instance with a same-named agent, and Mail
            # does not check the owner token when it retires a row.
            instance = _INSTANCE_SCOPE is not None
            omit_key = (instance
                        and registration["project_key"] == _INSTANCE_SCOPE.canonical_project_key)
            scope = ("AGENTSTACK_CLEANUP_INSTANCE_SCOPE=1 " if omit_key else
                     f'PROJECT_KEY={shlex.quote(registration["project_key"])} ')
            if instance:
                scope += (f'AGENTSTACK_CLEANUP_MAIL_INSTANCE_ID='
                          f'{shlex.quote(_INSTANCE_SCOPE.mail_instance_id)} '
                          f'AGENTSTACK_CLEANUP_AGENT_ID='
                          f'{shlex.quote(str(registration["agent_id"]))} ')
            inner = inner.replace(f"exec {shlex.quote(ABS_CLAUDE)}", shlex.quote(ABS_CLAUDE), 1)
            inner += (f'; CLAUDE_STATUS=$?; AGENTSTACK_CLEANUP_RETIRE_ONLY=1 '
                      f'{scope}/bin/bash {shlex.quote(cleanup)} {shlex.quote(session)}; '
                      'exit "$CLAUDE_STATUS"')
        else:
            exit_warning = "Cleanup helper unavailable; the Mail row stays active after this agent exits"

    # env -u TMUX -u TMUX_PANE: 端末プロセスに TMUX が継承されると
    # 以後の全ウィンドウへ幽霊 TMUX が伝播し、cx 等の `[[ -n "$TMUX" ]]` 判定が
    # 誤爆する(2026-06-02 調査)。dashboard が tmux 内から再起動された場合に備え剥がす。
    launch = _launch_claude_resume_tmux(
        ["tmux", "new-session", "-A", "-s", session, "-c", cwd,
         *[arg for key, value in resume_environment.items() for arg in ("-e", f"{key}={value}")],
         _login_shell(), "-lic", inner],
        title=session,
        open_terminal=open_terminal,
        replace_husk=replace_husk,
        **({"expected_husk": permission_husk or confirmed_husk} if permission_husk or confirmed_husk else {}),
    )
    if launch.get("ok"):
        if legacy_generation is not None:
            try:
                finished = module.finish_legacy_claude_migration(
                    pathlib.Path(RUNTIME_DIR), session, generation=legacy_generation, rollback=False)
                if not finished:
                    launch["warning"] = "Legacy Claude migration was superseded; current material was preserved"
            except Exception:
                launch["warning"] = "Legacy Claude migration undo remains; confirm startup before operator recovery"
        result = {
            "ok": True,
            "action": "resumed",
            "resume_mode": "mail",
            "detail": f"会話を tmux で再開 (sid {sid[:8]}… / {cwd})",
            "terminal": launch.get("adapter"),
        }
        if launch.get("warning") or exit_warning:
            result["warning"] = "; ".join(filter(None, (launch.get("warning"), exit_warning)))
        return result
    result = {"ok": False, "error": f"resume 起動失敗: {launch.get('error')}"}
    if launch.get("rollback_errors"):
        result["rollback_errors"] = launch["rollback_errors"]
    if legacy_generation is not None or resume_started:
        _rollback_claude_resume_local(session, registration, legacy_generation=legacy_generation,
                                     resume_started=resume_started, result=result, restore_mail=mail_was_retired)
    if mail_was_retired and legacy_generation is None:
        _rollback_claude_mail(session, registration, result)
    return result


def _codex_meta(path: str, *, cache_files=False) -> tuple[str | None, str | None]:
    """Codex rollout 1 行目 session_meta から (session_id, cwd) を返す。"""
    try:
        if path.endswith(".jsonl.zst"):
            sid, cwd = _codex_rollout_api()["archive_metadata"](path)
        elif cache_files:
            return _roster_codex_meta(os.path.realpath(path))
        else:
            sid, cwd = _codex_plain_meta(path)
        if not isinstance(cwd, str) or not os.path.isdir(cwd):
            cwd = None
        return (sid if isinstance(sid, str) else None), cwd
    except (OSError, ValueError, RecursionError):
        return None, None


# Match the SessionStart receipt writer and the archived rollout reader.
_CODEX_HEADER_BYTES = 256 * 1024


def _codex_plain_meta(path):
    with open(path, "rb") as handle:
        line = handle.readline(_CODEX_HEADER_BYTES + 1)
    if len(line) > _CODEX_HEADER_BYTES:
        return None, None
    record = json.loads(line.decode("utf-8", errors="ignore"))
    if not isinstance(record, dict) or record.get("type") != "session_meta":
        return None, None
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return None, None
    return payload.get("id"), payload.get("cwd")


def _roster_codex_meta(path, *, fs=None):
    """Cache the parsed header and check the current cwd separately."""
    try:
        version = (fs.version_reader(lambda: fs.file_version(path, follow_symlinks=True),
                                     lambda: file_version(path, follow_symlinks=True))
                   if fs is not None else lambda: file_version(path, follow_symlinks=True))
        sid, cwd = _ROSTER_HISTORY_FILES.get(("header", path),
                                            version,
                                            lambda: _codex_plain_meta(path))
        is_dir = fs.isdir if fs is not None else os.path.isdir
        return (sid if isinstance(sid, str) else None,
                cwd if isinstance(cwd, str) and is_dir(cwd) else None)
    except (OSError, ValueError, RecursionError):
        return None, None


def _worktree_root() -> str:
    """Return the persistent root used by spawn_child.sh for new worktrees."""
    install_root = os.environ.get("AGENTSTACK_HOME") or os.path.expanduser(
        "~/.agentstack"
    )
    configured = os.environ.get("AGENTSTACK_WORKTREE_ROOT") or os.path.join(
        install_root, "worktrees"
    )
    return os.path.abspath(os.path.expanduser(configured))


def _worktree_git_common_dir(cwd: str | None) -> str | None:
    """Return the shared Git directory of a linked worktree, else None.

    A linked worktree keeps its ``.git`` metadata in the source checkout's
    common directory. Resolving both Git paths distinguishes it from an
    ordinary checkout, where ``--git-dir`` and ``--git-common-dir`` are the
    same directory and the workspace already covers it."""
    if not cwd or not os.path.isdir(cwd):
        return None
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_")}

    def git_path(flag: str) -> str:
        try:
            result = subprocess.run(
                ["git", "-C", cwd, "rev-parse", "--path-format=absolute", flag],
                capture_output=True, text=True, timeout=3, env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return ""
        return result.stdout.strip() if result.returncode == 0 else ""
    git_dir = git_path("--git-dir")
    common = git_path("--git-common-dir")
    if not git_dir or not common:
        return None
    git_dir, common = os.path.realpath(git_dir), os.path.realpath(common)
    if git_dir == common or not os.path.isdir(common):
        return None
    # Only a linked worktree's git dir under <common>/worktrees/ is narrow
    # enough to grant. A separate git dir, or a common dir at HOME or an
    # ancestor of HOME, would expose far more than the worktree.
    worktrees = os.path.join(common, "worktrees")
    home = os.path.realpath(os.path.expanduser("~"))
    try:
        if git_dir == worktrees or os.path.commonpath([git_dir, worktrees]) != worktrees:
            return None
        # Compare by folder identity, not spelling: a case-insensitive volume
        # or a symlinked HOME must not hide that common is HOME or an ancestor.
        if any(os.path.samefile(common, path)
               for path in (home, *Path(home).parents)):
            return None
    except (OSError, ValueError):
        return None
    return common


def _codex_child_add_dirs(extra: list[str] | None = None, *,
                          cwd: str | None = None) -> list[str]:
    """Writable roots for a Codex agent launched by the product.

    Mirrors codex_child_add_dirs in hooks/spawn_child.sh: project, NEW AGENT
    presets and typeahead roots, install dir, worktree base, the shared Git
    common dir of a linked worktree, the pre-#57 /tmp/cc-worktrees
    compatibility root, ~/.claude, ~/.codex, then
    AGENTSTACK_CODEX_ADD_DIRS. Missing directories are dropped and duplicates
    collapse on realpath (macOS /tmp -> /private/tmp)."""
    worktree_common = _worktree_git_common_dir(cwd)
    raw: list[str] = [PROJECT_KEY or VAULT]
    raw += os.environ.get("AGENTSTACK_SPAWN_DIRS", "").split(":")
    raw += os.environ.get("AGENTSTACK_SPAWN_ROOTS", "").split(":")
    raw += [
        os.environ.get("AGENTSTACK_HOME") or os.path.expanduser("~/.agentstack"),
        _worktree_root(),
        *([worktree_common] if worktree_common else []),
        "/tmp/cc-worktrees",  # #57 migration compatibility; remove later.
        os.path.expanduser("~/.claude"),
        os.path.expanduser("~/.codex"),
    ]
    raw += list(extra or [])
    raw += os.environ.get("AGENTSTACK_CODEX_ADD_DIRS", "").split(":")
    seen: list[str] = []
    for entry in raw:
        if not entry:
            continue
        expanded = os.path.expanduser(entry)
        if not os.path.isdir(expanded):
            continue
        resolved = os.path.realpath(expanded)
        if resolved not in seen:
            seen.append(resolved)
    return seen


def _child_sandbox_mode() -> str:
    return codex_models.read_launcher_setting(
        "AGENTSTACK_CHILD_SANDBOX", install_home=os.path.dirname(HERE)
    ) or "off"


def _codex_child_launch_flags(extra_dirs: list[str] | None = None, *,
                              standalone: bool = False, child: bool = True,
                              cwd: str | None = None) -> str:
    """Sandbox, approval, network and writable roots for Codex resume.

    Parented starts use the common child sandbox setting and the configured child
    approval policy. Other starts retain the standalone sandbox behavior."""
    approval = os.environ.get("AGENTSTACK_CODEX_CHILD_APPROVAL", "").strip() or "never"
    network = os.environ.get("AGENTSTACK_CODEX_NETWORK", "").strip().lower() or "on"
    if child and not standalone:
        sandbox = "workspace-write" if _child_sandbox_mode() == "on" else "danger-full-access"
    else:
        legacy_value = codex_models.read_launcher_setting(
            "AGENTSTACK_CODEX_SANDBOX", install_home=os.path.dirname(HERE)
        )
        sandbox = "danger-full-access" if legacy_value == "danger-full-access" else "workspace-write"
        if sandbox == "danger-full-access":
            approval = "never"
    parts = [f"--sandbox {sandbox}"]
    if not standalone or sandbox == "danger-full-access":
        parts.append(f"--ask-for-approval {shlex.quote(approval)}")
    # No update screen in a product-launched Codex: its default choice runs
    # `npm install -g`, and nobody is there to decline it (#60).
    parts.append("-c check_for_update_on_startup=false")
    if network not in ("0", "off", "false", "no"):
        parts.append("-c sandbox_workspace_write.network_access=true")
    # Codex 0.179 rejects --add-dir alongside an explicit sandbox on resume.
    # Pass the roots as one TOML array scoped to this invocation (#1209).
    roots = _codex_child_add_dirs(extra_dirs, cwd=cwd)
    if roots:
        setting = "sandbox_workspace_write.writable_roots=" + json.dumps(roots, ensure_ascii=False)
        parts.append(f"-c {shlex.quote(setting)}")
    return " ".join(parts)


_CODEX_PROGRAMS = {"codex", "codex-cli"}
_CODEX_CHILD_STATE_MAX_BYTES = 65536


class _PrivateFileError(ValueError):
    """A private-file validation failure with a stable machine reason."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class _ResumeCapabilityError(ValueError):
    """A resume prerequisite failure with a public capability code."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_CHILD_RESUME_MODULES: dict[str, object] = {}


def global_child_resume(body: dict) -> dict:
    """Explicit stable client root only; no legacy registration lookup."""
    name = body.get('client_name')
    config = body.get('client_config')
    if not isinstance(name,str) or not isinstance(config,str):
        return {'ok':False,'error':'CONTEXT_REQUIRED'}
    prepare = body.get('prepare_only') is True and body.get('open') in (None, False)
    execute = body.get('prepare_only') is False and body.get('open') is True
    if not prepare and not execute:
        return {'ok':False,'error':'GLOBAL_EXECUTION_CONFIRMATION_REQUIRED'}
    library = pathlib.Path(__file__).resolve().parents[1] / 'bin/lib/agentstack-register.sh'
    command=['/bin/bash',str(library),'resume-child','--context',config,
        '--client-name',name,'--detached']
    if prepare:command.append('--prepare-only')
    completed = subprocess.run(command,capture_output=True,text=True,timeout=60)
    if completed.returncode:
        return {'ok':False,'error':completed.stderr.strip() or 'GLOBAL_RESUME_FAILED'}
    return json.loads(completed.stdout)


def _child_resume_helper_path() -> str:
    configured = os.environ.get("AGENTSTACK_CHILD_RESUME_HELPER", "").strip()
    install_home = os.environ.get("AGENTSTACK_HOME", "").strip()
    if install_home:
        candidates = [configured, os.path.join(install_home, "hooks", "child_resume.py")]
    else:
        candidates = [
            configured,
            os.path.join(HOOKS_DIR, "child_resume.py"),
            os.path.join(os.path.dirname(HERE), "hooks", "child_resume.py"),
        ]
    return next((path for path in candidates if path and os.path.isfile(path)), "")


def _child_resume_module():
    path = _child_resume_helper_path()
    if not path:
        raise _ResumeCapabilityError(
            "config_unrestorable", "Child resume helper is unavailable"
        )
    cached = _CHILD_RESUME_MODULES.get(path)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location("agentstack_child_resume", path)
    if spec is None or spec.loader is None:
        raise _ResumeCapabilityError(
            "config_unrestorable", "Child resume helper cannot be loaded"
        )
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise _ResumeCapabilityError(
            "config_unrestorable", "Child resume helper cannot be loaded"
        ) from exc
    if not all(
        hasattr(module, name)
        for name in ("ResumeStateError", "inspect_retained", "purge_expired")
    ):
        raise _ResumeCapabilityError(
            "config_unrestorable", "Child resume helper is incomplete"
        )
    _CHILD_RESUME_MODULES[path] = module
    return module


def _read_private_regular(path: str, label: str, limit: int, *, dir_fd: int | None = None,
                          require_private: bool = True) -> bytes:
    """Read one owner-owned regular file without following a final symlink.

    Private state requires mode 0600. A harness-owned preference such as dsh's
    `~/.dsh-tui/effort.json` is written by that harness with ordinary file
    permissions, so its caller opts out of the mode check while keeping the
    owner, regular-file, no-symlink and size checks.
    """

    try:
        info = os.lstat(path, dir_fd=dir_fd)
    except OSError as exc:
        if dir_fd is not None and isinstance(exc, FileNotFoundError):
            raise
        raise _PrivateFileError("unavailable", f"{label} is unavailable") from exc
    if not stat.S_ISREG(info.st_mode):
        raise _PrivateFileError("type", f"{label} is not a regular file")
    if info.st_uid != os.getuid():
        raise _PrivateFileError(
            "ownership", f"{label} is not owned by the dashboard user"
        )
    if require_private and stat.S_IMODE(info.st_mode) & 0o077:
        raise _PrivateFileError("permissions", f"{label} permissions must be 0600")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags, dir_fd=dir_fd)
    except OSError as exc:
        raise _PrivateFileError("unavailable", f"{label} is unavailable") from exc
    try:
        opened = os.fstat(descriptor)
        if not stat.S_ISREG(opened.st_mode) or opened.st_uid != os.getuid():
            raise _PrivateFileError("changed", f"{label} changed while it was opened")
        if require_private and stat.S_IMODE(opened.st_mode) & 0o077:
            raise _PrivateFileError(
                "permissions", f"{label} permissions must be 0600"
            )
        raw = os.read(descriptor, limit + 1)
    finally:
        os.close(descriptor)
    if len(raw) > limit:
        raise _PrivateFileError("size", f"{label} is too large")
    return raw


def _private_file_capability(
    error: _PrivateFileError, *, unavailable: str
) -> str:
    if error.reason in {"ownership", "permissions", "changed"}:
        return "credential_permission"
    return unavailable


def _codex_resume_child_home(
    session: str, registration: dict, *, allow_active: bool = False, with_state: bool = False,
    temporary_browser_probe=None,
) -> tuple:
    """Verify retained state and return the home target, profile and standalone flag."""

    if not _valid(session):
        raise _ResumeCapabilityError(
            "invalid_identity", "Codex child identity is unsafe"
        )
    module = _child_resume_module()
    try:
        state = module.inspect_retained(
            pathlib.Path(RUNTIME_DIR),
            session,
            agent_id=registration["agent_id"],
            project_key=registration["project_key"],
            program=registration["program"],
            allow_active=allow_active,
        )
    except module.ResumeStateError as exc:
        raise _ResumeCapabilityError(exc.code, str(exc)) from exc

    install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
    source_home = os.path.expanduser(
        os.environ.get("CODEX_HOME", "").strip() or "~/.codex"
    )
    runner = os.path.expanduser(
        os.environ.get("AGENTSTACK_MCP_PROXY", "").strip()
        or os.path.join(
            install_home,
            "integrations",
            "codex_app",
            "plugin",
            "scripts",
            "run-mcp.sh",
        )
    )
    if not os.path.isdir(source_home) or not (
        os.path.isfile(runner) and os.access(runner, os.X_OK)
    ):
        raise _ResumeCapabilityError(
            "config_unrestorable",
            "current Codex home or child Mail proxy is unavailable",
        )
    child_home = os.path.join(
        RUNTIME_DIR, "child-agents", f"{session}.codex-home"
    )
    if os.path.realpath(source_home) == os.path.realpath(child_home):
        raise _ResumeCapabilityError(
            "config_unrestorable",
            "current Codex home cannot be the generated child home",
        )
    # The tools record is applied by build-home; check it here too, so the
    # forecast does not say ready for a build that would fail.
    record = os.path.join(RUNTIME_DIR, "child-agents", f"{session}.tools.json")
    if os.path.lexists(record):
        tools_module = _child_tools_module()
        try:
            spec = tools_module.read_codex_record(record)
            if spec is not None:
                if spec["base"] == "mail-only" and state["codex_mcp_profile"] != "orrery-only":
                    raise tools_module.ToolsError("the tools record and the MCP profile disagree")
                import tomllib  # only here: build-home already needs Python 3.11

                config_path = os.path.join(source_home, "config.toml")
                config = tomllib.loads(pathlib.Path(config_path).read_text()) if os.path.exists(config_path) else {}
                overlay = os.environ.get("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "").strip()
                if overlay:
                    try:
                        extra = tomllib.loads(pathlib.Path(overlay).read_text())
                        module._drop_protected_overlay_tables(extra)
                        module._deep_merge(config, extra)
                    except (ValueError, OSError):
                        pass
                tools_module.codex_apply(config, spec, temporary_browser_probe=temporary_browser_probe)
        except (OSError, ValueError) as exc:
            raise _ResumeCapabilityError(
                "config_unrestorable",
                f"the tools this Codex child was started with cannot be restored: {exc}",
            ) from exc
    result = (child_home, state["codex_mcp_profile"], state.get("codex_standalone") is True)
    return (*result, state) if with_state else result


def _validate_codex_standalone_credential(session: str) -> None:
    """Require the private owner credential used by reserved re-registration."""

    token_key = re.sub(r"[^A-Za-z0-9_.-]", "_", session)
    token_path = os.path.join(RUNTIME_DIR, f"agent_token_{token_key}")
    try:
        token = _read_private_regular(
            token_path, "Codex standalone credential", 4096
        )
    except _PrivateFileError as exc:
        capability = (
            "credential_permission"
            if exc.reason in {"ownership", "permissions", "changed", "type"}
            else "credential_missing"
        )
        raise _ResumeCapabilityError(
            capability, str(exc)
        ) from exc
    if not token.strip():
        raise _ResumeCapabilityError(
            "credential_missing", "Codex standalone credential is empty"
        )


def _claude_resume_material(session: str) -> tuple[dict, str, dict | None]:
    """Validate retained child state or an existing top-level owner credential."""
    if not _valid(session):
        raise _ResumeCapabilityError("invalid_identity", "Unsafe Claude identity")
    registration = _claude_registration(session)
    if registration is None:
        raise _ResumeCapabilityError("registration_missing", "Claude registration unavailable")
    state_path = os.path.join(RUNTIME_DIR, "child-agents", f"{session}.json")
    tombstone = os.path.join(RUNTIME_DIR, "child-resume-tombstones",
                             f"{registration['agent_id']}.json")
    state = None
    if os.path.lexists(state_path):
        module = _child_resume_module()
        try:
            if not hasattr(module, "inspect_legacy_claude"):
                raise _ResumeCapabilityError("config_unrestorable", "Child resume helper needs updating")
            state = module.inspect_legacy_claude(
                pathlib.Path(RUNTIME_DIR), session, agent_id=registration["agent_id"],
                project_key=registration["project_key"], program=registration["program"],
            )
            if state is not None:
                _legacy_claude_retention_days()
                registration = _legacy_claude_owned_registration(session, registration)
            else:
                state = module.inspect_retained(
                    pathlib.Path(RUNTIME_DIR), session, agent_id=registration["agent_id"],
                    project_key=registration["project_key"], program=registration["program"],
                )
        except module.ResumeStateError as exc:
            raise _ResumeCapabilityError(exc.code, str(exc)) from exc
    try:
        raw = _read_private_regular(os.path.join(RUNTIME_DIR, f"agent_token_{session}"),
                                    "Claude owner credential", 4096)
        token = raw.decode("utf-8").strip() if isinstance(raw, bytes) else raw.strip()
    except _PrivateFileError as exc:
        code = "credential_permission" if exc.reason in {"ownership", "permissions", "changed", "type"} else "credential_missing"
        raise _ResumeCapabilityError(code, "Claude owner credential unavailable") from exc
    except UnicodeDecodeError as exc:
        raise _ResumeCapabilityError("credential_missing", "Invalid Claude credential") from exc
    if not token:
        raise _ResumeCapabilityError("credential_missing", "Claude owner credential is empty")
    if state is None and os.path.lexists(tombstone):
        try:
            raw = _read_private_regular(tombstone, "Claude retention tombstone", 16384)
        except _PrivateFileError:
            raise _ResumeCapabilityError("credential_permission", "Claude retention tombstone is unsafe") from None
        removed = _claude_retention_record(raw, registration)
        if removed["reason"] != "retention_expired" or not _claude_expiry_recovered(registration, removed, token):
            raise _ResumeCapabilityError(removed["reason"], "Claude resume material was removed")
        registration = {**registration, "recovered_after_expiry": True}
    if state is not None and not secrets.compare_digest(token.encode(), state["registration_token"].encode()):
        raise _ResumeCapabilityError("identity_mismatch", "Claude credential changed during validation")
    if state is not None:
        if not os.path.isfile(os.path.join(HOOKS_DIR, "cleanup-child-agent.sh")):
            raise _ResumeCapabilityError("config_unrestorable", "Child cleanup helper unavailable")
        runner = _claude_resume_proxy_runner()
        if not os.path.isfile(runner) or not os.access(runner, os.X_OK):
            raise _ResumeCapabilityError("config_unrestorable", "Child Mail proxy unavailable")
    return registration, token, state


def _claude_retention_record(raw: bytes, registration: dict) -> dict:
    try:
        removed = json.loads(raw)
        if (not isinstance(removed, dict)
                or any(removed.get(key) != registration[key] for key in ("agent_id", "agent_name", "project_key"))
                or removed.get("reason") not in {"purged", "retention_expired"}):
            raise ValueError()
    except (ValueError, TypeError):
        raise _ResumeCapabilityError("identity_mismatch", "Claude retention tombstone is invalid") from None
    return removed


def _claude_expiry_recovered(registration: dict, removed: dict, token: str) -> bool:
    """Require a completed local activation and its current operator receipt."""
    if removed.get("provider") != "claude":
        return False
    identity_path = os.path.join(RUNTIME_DIR, f"agent_token_{registration['agent_name']}.identity.json")
    try:
        identity = json.loads(_read_private_regular(identity_path, "Enrollment identity", 4096))
        fingerprint = hashlib.sha256(token.encode()).hexdigest()[:16]
        if (not isinstance(identity, dict) or identity.get("kind") != "orrery-enrollment-active-v1"
                or any(identity.get(key) != registration[key] for key in ("agent_id", "agent_name", "project_key"))
                or identity.get("credential_fingerprint") != fingerprint):
            return False
        purged = _child_resume_module()._parse_timestamp(removed.get("purged_at"), "purged_at")
        # The receipt and credential generation commit in one Mail transaction.
        with _db() as con:
            receipt = con.execute(
                """SELECT r.created_at FROM enrollment_requests r
                   JOIN mail_instances m ON m.id=1 AND m.instance_id=r.server_instance_id
                   JOIN agents a ON a.id=r.agent_id AND a.credential_generation=r.new_generation
                   JOIN projects p ON p.id=a.project_id AND p.human_key=r.project_key
                   WHERE r.request_id=? AND r.server_instance_id=? AND r.agent_id=? AND r.project_key=?
                     AND a.name=? AND a.program=? AND a.registration_token=?
                     AND r.result='accepted' AND r.reason='operator-recover' AND r.operation='recover'
                     AND r.new_generation=? AND r.new_fingerprint=?""",
                (identity.get("request_id"), identity.get("server_instance_id"), registration["agent_id"],
                 registration["project_key"], registration["agent_name"], registration["program"], token,
                 identity.get("credential_generation"), fingerprint),
            ).fetchone()
        if receipt is None:
            return False
        recovered = datetime.fromisoformat(receipt[0])
        # SQLite stores the enrollment timestamp in UTC without an offset.
        return (recovered if recovered.tzinfo else recovered.replace(tzinfo=timezone.utc)) > purged
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return False



_CLAUDE_MAIL_UNAVAILABLE = {
    "credential_absent": "The owner credential file is missing.",
    "retention_expired": "The retained Mail credential has expired.",
    "mail_schema_unsupported": "The running ORRERY Mail needs an update and restart for owner authentication.",
}

# What the person running the machine can do about it. Only an old Mail has a
# fix: a missing or expired credential cannot be recovered from the dashboard.
_CLAUDE_MAIL_REMEDY = {
    "mail_schema_unsupported": (
        "To keep Mail, update ORRERY Mail before resuming. For the Mail this project's installer "
        "deployed: in an up-to-date orrery-telemetry checkout run "
        "./scripts/install.sh --update-mail --dry-run, then ./scripts/install.sh --update-mail. "
        "If the dry run refuses, stop and follow https://github.com/gyroid-eth/orrery/blob/master/docs/agentstack-mail-update.md instead. "
        "Afterwards this agent's resume should no longer say WITHOUT MAIL; a conversation already "
        "resumed without Mail must exit first. Without the update, resuming stays conversation only."
    ),
}


def _claude_conversation_reason(session: str, *, read_register_parameters=None) -> tuple[dict, str | None]:
    """Inspect all existing material before classifying a known safe absence.

    No mutations, RPC registration, guessed identity, or exception-message matching.
    Missing/schema-old/expired are conversation-only; unsafe or ambiguous remains fatal.
    """
    if not _valid(session):
        raise _ResumeCapabilityError("invalid_identity", "Unsafe Claude identity")
    registration = _claude_registration(session)
    if registration is None:
        raise _ResumeCapabilityError("registration_missing", "Claude registration unavailable")
    root = os.path.join(RUNTIME_DIR, "child-agents")
    state_path = os.path.join(root, f"{session}.json")
    token_path = os.path.join(RUNTIME_DIR, f"agent_token_{session}")
    module = _child_resume_module()
    def read_optional(path, label, limit):
        try:
            os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError:
            raise _ResumeCapabilityError("config_unrestorable", "Resume material cannot be inspected") from None
        try:
            return _read_private_regular(path, label, limit)
        except _PrivateFileError:
            raise _ResumeCapabilityError("credential_permission", "Existing resume material is unsafe or unreadable") from None
    read_optional(os.path.join(root, f".{session}.resume.lock"), "Claude resume lock", 4096)
    raw = read_optional(state_path, "Claude child state", module.MAX_STATE_BYTES)
    token_raw = read_optional(token_path, "Claude owner credential", 4096)
    config_raw = read_optional(os.path.join(root, f"{session}.mcp.json"), "Claude proxy config", module.MAX_STATE_BYTES)
    if config_raw is not None:
        try:
            config = json.loads(config_raw)
            if not isinstance(config, dict) or not isinstance(config.get("mcpServers"), dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            raise _ResumeCapabilityError("config_unrestorable", "Existing Claude proxy config is invalid") from None
    token = None
    if token_raw is not None:
        try:
            token = token_raw.decode("utf-8").strip()
        except UnicodeDecodeError:
            raise _ResumeCapabilityError("credential_missing", "Existing Claude credential is invalid") from None
        if not token:
            raise _ResumeCapabilityError("credential_missing", "Existing Claude credential is empty")
    legacy = False
    expired = False
    if raw is not None:
        try:
            state = json.loads(raw)
            if not isinstance(state, dict):
                raise ValueError()
        except (ValueError, UnicodeDecodeError):
            raise _ResumeCapabilityError("config_unrestorable", "Existing Claude state is invalid") from None
        legacy = set(state) == {"agent_name", "project_key", "registration_token"}
        try:
            if legacy:
                if state["agent_name"] != session or state["project_key"] != registration["project_key"]:
                    raise module.ResumeStateError("identity_mismatch", "Legacy Claude identity mismatch")
            else:
                module._validate_identity(state, agent_name=session, agent_id=registration["agent_id"],
                                          project_key=registration["project_key"], program=registration["program"])
                if not module._retained_shape(state) or state.get("program") != registration["program"]:
                    raise module.ResumeStateError("config_unrestorable", "Claude state is incomplete")
                if state.get("resume_in_progress_at") is None:
                    module.require_retired(state)
                module._parse_timestamp(state.get("retired_at"), "retired_at")
                expiry = module._parse_timestamp(state.get("resume_expires_at"), "resume_expires_at")
                expired = module._utc_now(None) >= expiry
            saved_token = state.get("registration_token")
            if not isinstance(saved_token, str) or not saved_token or len(saved_token) > 4096:
                raise module.ResumeStateError("credential_missing", "Saved Claude credential is invalid")
            try:
                saved_bytes = saved_token.encode("utf-8")
            except UnicodeEncodeError:
                raise module.ResumeStateError("credential_missing", "Saved Claude credential is invalid") from None
            if token is not None and not secrets.compare_digest(token.encode(), saved_bytes):
                raise module.ResumeStateError("identity_mismatch", "Claude credentials belong to different registrations")
            if state.get("resume_in_progress_at") is not None:
                raise module.ResumeStateError("config_unrestorable", module.RESUME_NOT_FINISHED)
        except module.ResumeStateError as exc:
            raise _ResumeCapabilityError(exc.code, str(exc)) from exc
    # Pending wins over missing/expiry, even when no state remains.
    for suffix in ("registration-pending", "legacy-migration"):
        if os.path.lexists(os.path.join(root, f".{session}.{suffix}.json")):
            raise _ResumeCapabilityError("config_unrestorable", "Claude registration or migration is pending")
    tombstone = read_optional(os.path.join(RUNTIME_DIR, "child-resume-tombstones", f"{registration['agent_id']}.json"),
                              "Claude retention tombstone", 16384)
    if tombstone is not None:
        removed = _claude_retention_record(tombstone, registration)
        if removed["reason"] == "purged":
            raise _ResumeCapabilityError("purged", "Claude resume material was explicitly purged")
        expired = raw is not None or token is None or not _claude_expiry_recovered(registration, removed, token)
    if expired:
        return registration, "retention_expired"
    if token is None:
        return registration, "credential_absent"
    if legacy:
        # A known older advertised schema is different from a failed tools/list.
        _legacy_claude_owned_registration(session, registration)
        allowed = (read_register_parameters() if read_register_parameters is not None
                   else _mcp_tool_parameters("register_agent"))
        if allowed is not None and "existing_agent_id" not in allowed:
            return registration, "mail_schema_unsupported"
    return registration, None


def _conversation_mail_fields(reason: str) -> dict:
    remedy = _CLAUDE_MAIL_REMEDY.get(reason, "")
    return {"mail_status": "unavailable", "mail_reason": reason,
            "mail_message": " ".join(filter(None, (
                "This agent cannot send or receive ORRERY Mail.", _CLAUDE_MAIL_UNAVAILABLE[reason], remedy))),
            **({"mail_remedy": remedy} if remedy else {})}


def _launch_claude_conversation(session: str, sid: str, path: str, cwd: str, reason: str, *,
                                open_terminal: bool | None, replace_husk: bool,
                                tools: dict | None, expected_husk: str | None = None,
                                launch_model: str | None = None) -> dict:
    module = _child_resume_module()
    selection = _child_tools_module()
    # Use the restrictive Claude plan for approvals and Chrome's opt-in flag.
    # The standard Mail proxy is never added to this plan's servers.
    try:
        spec = selection.normalize("mail-only", tools)
        chosen = spec["tools"]
        if (set(chosen) - {"browser", "mcp", "screen"}
                or set(chosen.get("mcp", ())) - {selection.SCREEN_SERVER}
                or ("screen" in chosen and chosen["screen"]["server"] != selection.SCREEN_SERVER)):
            raise selection.ToolsError("Conversation-only resume supports only browser and orrery-screen")
        chrome = "browser" in chosen
        plan = (selection.claude_plan(spec, cwd=cwd, chrome=chrome,
                                    claude_json=_env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json"))
                if chosen else {"servers": {}, "flags": ["--no-chrome"]})
    except selection.ToolsError as exc:
        raise _ResumeCapabilityError("config_unrestorable", str(exc)) from exc
    # Serialize with modern migration/purge. Revalidate immediately before the
    # gated launch; no canonical state, token, proxy config or Mail row is changed.
    try:
        with module._AgentLock(pathlib.Path(RUNTIME_DIR) / "child-agents" / f".{session}.resume.lock", exclusive=True):
            registration, current = _claude_conversation_reason(session)
            if current != reason:
                raise _ResumeCapabilityError("identity_mismatch", "Claude resume prerequisites changed")
            fields = _conversation_mail_fields(reason)
            environment = {
                "AGENT_NAME": session, "CLAUDECODE": "1", "AGENTSTACK_RESERVED_IDENTITY": "1",
                "AGENTSTACK_MAIL_DISABLED": "1", "AGENTSTACK_MAIL_DISABLED_REASON": reason,
                "AGENTSTACK_RUNTIME_DIR": RUNTIME_DIR, "AGENTSTACK_PROJECT_KEY": registration["project_key"],
            }
            notice = fields["mail_message"] + " Do not register, recover credentials, or use Mail from this conversation."
            if fields.get("mail_remedy"):
                # The remedy restarts the shared Mail: it is the person's to choose, not this agent's.
                notice += " Leave the Mail update to the person running this machine; do not run it yourself."
            prompt = notice
            if chrome:
                prompt += "\n\n" + _claude_chrome_policy_module().policy_text(
                    chosen["browser"]["device"], standalone=True)

            screen_state = _screen_http().state_module(HOOKS_DIR)
            screen_mode = selection.screen_mode(spec)
            screen_store = screen_state.Store(RUNTIME_DIR)
            # A competing resume can finish while this one waits for the lock.
            # Leave the already running generation's permissions alone.
            if (screen_mode is not None or screen_store.path.exists()) and _has_session(session):
                current_row = lookup_agent(session) if replace_husk else None
                if not current_row or current_row.get("category") != "finished":
                    return {"ok": False, "error": "A Claude session is already running", **fields}
            screen_target = dict(project=registration["project_key"], runtime=screen_state.launch_runtime(RUNTIME_DIR),
                                 agent=session, generation=secrets.token_hex(16))
            try:
                # Action path: this launches a conversation and may create a
                # binding, so the relay interpreter is checked now.
                screen = screen_state.definition(
                    RUNTIME_DIR, screen_target["project"], session, screen_target["generation"],
                    screen_mode,
                    origin=f"http://127.0.0.1:{PORT}", mail_env=MAIL_ENV_PATH,
                    allow_cached=False,
                )
            except screen_state.ScreenStateError as exc:
                raise _ResumeCapabilityError("config_unrestorable", str(exc)) from exc
            except (OSError, sqlite3.Error) as exc:
                raise _ResumeCapabilityError("config_unrestorable", "Computer use launch state unavailable") from exc
            if screen is not None:
                plan["servers"][selection.SCREEN_SERVER] = screen
            generation = screen_target["generation"] if screen is not None else ""
            environment[_CLAUDE_CONVERSATION_TOOLS_ENV] = f"{int(chrome)}:{generation}"
            config = json.dumps({"mcpServers": plan["servers"]}, separators=(",", ":"))
            settings = {"disableAllHooks": True}
            flags = plan["flags"]
            if "--settings" in flags:
                index = flags.index("--settings")
                settings.update(json.loads(flags[index + 1]))
                flags = flags[:index] + flags[index + 2:]
            command = [ABS_CLAUDE, "--resume", sid, "-n", session, *(["--model", launch_model] if launch_model else []),
                       "--strict-mcp-config", "--mcp-config", config,
                       "--settings", json.dumps(settings, separators=(",", ":")), *flags,
                       *(["--chrome"] if chrome else []), "--append-system-prompt", prompt]
            _resume_windows_interop(environment, spec)
            inner = ('unset CHILD_REGISTRATION_TOKEN PARENT_AGENT CLAUDE_CHILD_MCP_CONFIG '
                     'AGENTSTACK_CLAUDE_LAUNCH_ID MCP_AGENT_MAIL_TOKEN; '
                     'export PATH="$HOME/.local/bin:$PATH"; ' +
                     ''.join(f"export {key}={shlex.quote(value)}; " for key, value in environment.items()) +
                     _resume_ego_shell_environment(spec) +
                     "printf '%s\n' " + shlex.quote(notice) + "; exec " + shlex.join(command))
            launch = _launch_claude_resume_tmux(
                ["tmux", "new-session", "-A", "-s", session, "-c", cwd,
                 *[arg for key, value in environment.items() for arg in ("-e", f"{key}={value}")],
                 _login_shell(), "-lic", inner], title=session, open_terminal=open_terminal, replace_husk=replace_husk,
                conversation=(registration, sid, path),
                **({"expected_husk": expected_husk} if expected_husk else {}))
            if not launch.get("ok") and screen is not None:
                try:
                    screen_store.revoke(screen_target)
                except (OSError, ValueError, sqlite3.Error):
                    launch.setdefault("rollback_errors", []).append("Computer use launch state could not be revoked")
    except module.ResumeStateError as exc:
        raise _ResumeCapabilityError(exc.code, str(exc)) from exc
    if not launch.get("ok"):
        return {"ok": False, "error": "Conversation resume startup failed", **fields,
                **({"rollback_errors": launch["rollback_errors"]} if launch.get("rollback_errors") else {})}
    _invalidate_resume_capability_cache(session)
    return {"ok": True, "action": "resumed", "resume_mode": "conversation_only", "resume_capability": "ready",
            "detail": f"Conversation resumed in tmux (sid {sid[:8]}… / {cwd}); Mail unavailable",
            "terminal": launch.get("adapter"), **fields,
            **({"tools": chosen} if tools is not None else {}),
            **({"warning": launch["warning"]} if launch.get("warning") else {})}


def _claude_row_mail_fields(row: dict, *, category: str, session_state: dict | None = None,
                            read_conversation_reason=None) -> dict:
    program = row.get("program") or ""
    if program and not program.startswith("claude"):
        return {}
    # A running conversation-only session retains its explicit warning across
    # dashboard restarts. There is no inferred/secret runtime sidecar. Only
    # _launch_claude_conversation sets the tmux marker, so an empty program is
    # read too: the running row of a retired owner has no Mail program.
    if row.get("running"):
        if session_state is not None:
            reason = session_state.get("mail_disabled_reason", "") if session_state.get("mail_disabled") == "1" else ""
        else:
            try:
                disabled = _tmux_session_env(row["name"], "AGENTSTACK_MAIL_DISABLED")
                reason = _tmux_session_env(row["name"], "AGENTSTACK_MAIL_DISABLED_REASON") if disabled == "1" else ""
            except (OSError, subprocess.SubprocessError):
                reason = ""
        return _conversation_mail_fields(reason) if reason in _CLAUDE_MAIL_UNAVAILABLE else {}
    if not program:
        return {}
    # `resume_capability` says whether the conversation can be resumed; it is
    # `ready` for conversation-only resumes too. `resume_mode` is what
    # /api/jump will do (#145): `mail` authenticates the owner and unretires
    # it or refuses without launching; `conversation_only` never touches Mail.
    # `verification_required` has already passed these material checks.
    if category in _RESUME_CATEGORIES and row.get("resume_capability") in {"ready", "verification_required"}:
        try:
            _, reason = (read_conversation_reason or _claude_conversation_reason)(row["name"])
        except _ResumeCapabilityError:
            return {}
        if reason:
            return {"resume_mode": "conversation_only", **_conversation_mail_fields(reason)}
        return {"resume_mode": "mail"}
    return {}

def _claude_resume_proxy_runner() -> str:
    install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
    return os.environ.get("AGENTSTACK_MCP_PROXY") or os.path.join(
        install_home, "integrations", "codex_app", "plugin", "scripts", "run-mcp.sh")


def _write_claude_resume_mcp_config(session: str, registration: dict, *, parent=None,
                                    standalone: bool = False,
                                    servers: dict | None = None) -> str:
    """Regenerate the same child-owned proxy routing used on fresh spawn.

    hooks/child_tools.py builds the file for both the launcher and this
    resume: the proxy under every ORRERY Mail name, plus the selected servers.
    ``parent`` is the one spawn_child recorded in the child state; without it
    the resumed proxy reports the child as a root with no parent.
    """
    if parent is not None and (not isinstance(parent, str)
                               or not _child_resume_module().PROXY_PARENT_AGENT.fullmatch(parent)):
        raise _ResumeCapabilityError("config_unrestorable", "The recorded parent cannot be given to the Mail proxy")
    proxy = {"command": _claude_resume_proxy_runner(), "args": [], "env": {
        "AGENTSTACK_PROXY_AGENT_NAME": session,
        "AGENTSTACK_PROXY_TOKEN_FILE": os.path.join(RUNTIME_DIR, f"agent_token_{session}"),
        "AGENTSTACK_PROXY_PROGRAM": "claude-code",
        "AGENTSTACK_PROJECT_KEY": registration["project_key"],
        "AGENTSTACK_MCP_URL": _env_text("AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"),
        "AGENTSTACK_MAIL_ENV": MAIL_ENV_PATH,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": MAIL_HTTP_BEARER_MODE,
        "AGENTSTACK_RUNTIME_DIR": RUNTIME_DIR,
    }}
    if parent:
        proxy["env"]["AGENTSTACK_PROXY_PARENT_AGENT"] = parent
    elif standalone:
        proxy["env"]["AGENTSTACK_PROXY_STANDALONE"] = "1"
    if os.environ.get("AGENTSTACK_PYTHON", "").strip():
        proxy["env"]["AGENTSTACK_PYTHON"] = os.environ["AGENTSTACK_PYTHON"]
    config = _child_tools_module().claude_config(
        proxy, claude_json=_env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json"), servers=servers)
    path = pathlib.Path(RUNTIME_DIR) / "child-agents" / f"{session}.mcp.json"
    _child_resume_module()._atomic_json(path, config)
    return str(path)


def _legacy_claude_retention_days() -> int:
    try:
        days = int(_env_text("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30"))
    except ValueError as exc:
        raise _ResumeCapabilityError("config_unrestorable", "Invalid child retention setting") from exc
    if days <= 0:
        raise _ResumeCapabilityError("retention_expired", "Legacy child retention is disabled")
    return days


def _legacy_claude_owned_registration(session: str, registration: dict) -> dict:
    """Never call registration to create or claim a legacy owner identity."""
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            row = con.execute(
                "SELECT a.id, a.name, a.program, p.id AS project_id, p.human_key, "
                "(a.registration_token IS NOT NULL AND length(trim(a.registration_token)) > 0) AS has_owner "
                "FROM agents a JOIN projects p ON a.project_id=p.id "
                "WHERE a.id=? AND a.name=? COLLATE BINARY AND p.human_key=? COLLATE BINARY",
                (registration["agent_id"], session, registration["project_key"]),
            ).fetchone()
    except (OSError, sqlite3.Error):
        raise _ResumeCapabilityError("registration_missing", "Original Claude owner registration unavailable") from None
    if row is None:
        raise _ResumeCapabilityError("registration_missing", "Original Claude registration does not exist")
    if row["program"] not in {"claude", "claude-code"} or row["program"] != registration["program"]:
        raise _ResumeCapabilityError("identity_mismatch", "Original Claude registration changed")
    if not row["has_owner"]:
        raise _ResumeCapabilityError("credential_missing", "Original Claude registration has no owner; refusing enrollment")
    result = {**registration, "project_id": int(row["project_id"])}
    if "project_id" in registration and result["project_id"] != registration["project_id"]:
        raise _ResumeCapabilityError("identity_mismatch", "Original Claude project changed")
    return result


def _rollback_claude_resume_local(session: str, registration: dict, *, legacy_generation: str | None,
                                resume_started: bool, result: dict, restore_mail: bool = False) -> None:
    try:
        module = _child_resume_module()
    except Exception:
        result.setdefault("rollback_errors", []).append("Claude resume material recovery helper unavailable")
        return
    if legacy_generation is not None:
        try:
            # An intentional purge/new attempt wins. A stale rollback is a no-op.
            module.finish_legacy_claude_migration(
                pathlib.Path(RUNTIME_DIR), session, generation=legacy_generation, rollback=True,
                before_finish=(lambda: _rollback_claude_mail(session, registration, result)) if restore_mail else None,
            )
        except Exception:
            result.setdefault("rollback_errors", []).append("Legacy Claude material could not be restored")
    elif resume_started:
        for action in (
            lambda: module.discard_generated(pathlib.Path(RUNTIME_DIR), session),
            lambda: module.cancel_resume(pathlib.Path(RUNTIME_DIR), session,
                                         agent_id=registration["agent_id"], project_key=registration["project_key"]),
        ):
            try:
                action()
            except Exception:
                result.setdefault("rollback_errors", []).append("Claude child resume material could not be restored")


def _register_claude_resume(session: str, registration: dict, token: str, *, legacy: bool = False,
                            existing_owner: bool = False) -> bool:
    """Authenticate the saved identity and capture its authoritative Mail state."""
    existing_owner = existing_owner or legacy or registration.get("recovered_after_expiry")
    if existing_owner:
        registration = _legacy_claude_owned_registration(session, registration)
    arguments = {
        "project_key": registration["project_key"], "name": session,
        "program": registration["program"], "model": registration.get("model", ""),
        "task_description": registration.get("task_description", ""),
        "registration_token": token,
    }
    if existing_owner:
        arguments["existing_agent_id"] = registration["agent_id"]
    registered = _mcp_call("register_agent", arguments)
    if not registered.get("ok"):
        if registered.get("error_code") == "existing_owner_authentication_unavailable":
            raise _ResumeCapabilityError(
                "config_unrestorable",
                "Update and restart the dashboard and bundled ORRERY Mail together; "
                "existing-owner authentication support could not be confirmed",
            )
        raise _ResumeCapabilityError("credential_missing", "Claude owner authentication failed; refusing resume")
    data = registered.get("data") or {}
    if (type(data.get("id")) is not int or data["id"] != registration["agent_id"]
            or data.get("name") != session):
        raise _ResumeCapabilityError("identity_mismatch", "Claude registration changed; refusing resume")
    if existing_owner and (data.get("program") != registration["program"]
                           or type(data.get("project_id")) is not int
                           or data["project_id"] != registration["project_id"]):
        raise _ResumeCapabilityError("identity_mismatch", "Claude owner authentication returned another project/provider")
    return bool(data.get("retired_at"))


def _set_claude_mail_retired(session: str, registration: dict, *, retired: bool) -> None:
    project_key = registration["project_key"]
    active = _mcp_call("retire_agent" if retired else "unretire_agent", {
        "project_key": project_key, "agent_name": session,
    })
    data = active.get("data") or {}
    accepted_keys = (project_key,)
    if _INSTANCE_SCOPE is not None and project_key == _INSTANCE_SCOPE.canonical_project_key:
        # _mcp_call omits the canonical key in instance scope, and Mail echoes
        # the argument it received. Any other project key is still refused.
        accepted_keys = (project_key, None)
    if (not active.get("ok") or data.get("status") != ("retired" if retired else "active")
            or data.get("agent_name") != session
            or data.get("project_key", "") not in accepted_keys):
        raise _ResumeCapabilityError("config_unrestorable", "Claude Mail could not be unretired; refusing resume")


def _rollback_claude_mail(session: str, registration: dict, result: dict) -> None:
    try:
        _set_claude_mail_retired(session, registration, retired=True)
    except Exception:
        result.setdefault("rollback_errors", []).append("Claude Mail retirement could not be restored")


RESUME_CAPABILITY_MESSAGES = {
    "ready": "Resume prerequisites are verified.",
    "verification_required": (
        "Transcript ownership and working directory will be verified on resume."
    ),
    "not_required": "This session is already available without transcript resume.",
    "invalid_identity": "The saved agent identity is not safe to resume.",
    "unsupported_provider": "This provider does not support transcript resume.",
    "no_history": "No verified transcript is available for this agent.",
    "zstd_unavailable": "A Zstandard decoder is required to read this Codex transcript.",
    "compressed_history_invalid": "The compressed Codex transcript is damaged or unreadable.",
    "legacy_state_incomplete": "This legacy child record is missing metadata required for resume.",
    "cwd_missing": "The original working directory is unavailable.",
    "terminal_unavailable": "No supported terminal adapter is configured.",
    "cli_missing": "The provider CLI or resume bootstrap is unavailable.",
    "registration_missing": "The original project registration cannot be verified.",
    "provenance_missing": (
        "This Codex row predates child provenance and cannot be resumed safely."
    ),
    "credential_missing": "The saved owner credential is unavailable or invalid.",
    "credential_permission": "The saved owner credential permissions are unsafe.",
    "identity_mismatch": "The saved identity does not match this row.",
    "config_unrestorable": "The resume configuration or Mail restoration could not be completed safely.",
    "retention_expired": "The child resume retention period has expired.",
    "purged": "The retained child resume material was explicitly purged.",
}

_RESUME_CATEGORIES = frozenset({"finished", "gone", "retired"})
_CODEX_MCP_PROFILES = frozenset({"inherit", "orrery-only"})
_RESUME_CAPABILITY_CACHE_TTL = 10.0
_RESUME_CAPABILITY_CACHE_MAX = 4096
_RESUME_CAPABILITY_CACHE: dict[tuple, tuple[float, str]] = {}
_RESUME_CAPABILITY_CACHE_LOCK = threading.Lock()


def _invalidate_resume_capability_cache(session: str) -> None:
    with _RESUME_CAPABILITY_CACHE_LOCK:
        for key in list(_RESUME_CAPABILITY_CACHE):
            if key[0] == session:
                _RESUME_CAPABILITY_CACHE.pop(key, None)


def _codex_resume_provenance(
    session: str,
    *,
    registration: dict | None = None,
    transcript_path: str | None = None,
) -> tuple[dict | None, str | None]:
    """Return verified, non-secret child provenance from a bound receipt.

    The receipt is independent of private child material and therefore still
    distinguishes a managed child from an unmanaged Codex session after expiry
    or explicit purge removes state and credentials. Current private state is a
    compatibility source for a launch that has not produced its first receipt.
    """

    registration = registration or _codex_registration(session)
    transcript_path = transcript_path or _codex_transcript_path(session)
    if registration is not None and transcript_path:
        try:
            receipt = _read_codex_receipt(registration["agent_id"])
        except FileNotFoundError:
            pass
        except _PrivateFileError as exc:
            return None, _private_file_capability(exc, unavailable="config_unrestorable")
        except (OSError, ValueError, RecursionError):
            return None, "config_unrestorable"
        else:
            identity_matches = (
                isinstance(receipt, dict)
                and receipt.get("schema_version") == 2
                and receipt.get("binding_kind") == "self"
                and receipt.get("provider") == "codex"
                and receipt.get("program") == registration["program"]
                and type(receipt.get("agent_id")) is int
                and receipt["agent_id"] == registration["agent_id"]
                and receipt.get("agent_name") == session
                and receipt.get("project_key") == registration["project_key"]
                and receipt.get("registered_by") == session
                and isinstance(receipt.get("transcript_path"), str)
                and (resolved_receipt := _resolve_codex_rollout(session, receipt["transcript_path"]))
                and os.path.realpath(resolved_receipt) == os.path.realpath(transcript_path)
            )
            if not identity_matches:
                value = receipt if isinstance(receipt, dict) else None
                return value, "identity_mismatch"
            provenance = {
                key: receipt.get(key)
                for key in (
                    "agent_id",
                    "agent_name",
                    "project_key",
                    "provider",
                    "program",
                    "launch_origin",
                    "codex_mcp_profile",
                )
            }
            child = (
                provenance["launch_origin"] == "child"
                and isinstance(provenance["codex_mcp_profile"], str)
                and provenance["codex_mcp_profile"] in _CODEX_MCP_PROFILES
            )
            standalone = (
                provenance["launch_origin"] == "standalone"
                and provenance["codex_mcp_profile"] is None
            )
            if child or standalone:
                return provenance, None
            return provenance, "provenance_missing"

    state_path = os.path.join(RUNTIME_DIR, "child-agents", f"{session}.json")
    try:
        os.lstat(state_path)
    except FileNotFoundError:
        return None, "provenance_missing"
    except OSError:
        return None, "config_unrestorable"
    try:
        state = json.loads(
            _read_private_regular(
                state_path, "Codex child state", _CODEX_CHILD_STATE_MAX_BYTES
            ).decode("utf-8")
        )
    except _PrivateFileError as exc:
        return None, _private_file_capability(
            exc, unavailable="config_unrestorable"
        )
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None, "config_unrestorable"
    if not isinstance(state, dict):
        return None, "config_unrestorable"
    if (
        state.get("launch_origin") != "child"
        or not isinstance(state.get("codex_mcp_profile"), str)
        or state.get("codex_mcp_profile") not in _CODEX_MCP_PROFILES
    ):
        return state, "provenance_missing"
    return state, None


def _native_resume_launcher_ready():
    try:
        return bool(re.search(r'^NATIVE_RESUME_CONTRACT=1$', Path(SPAWN_SCRIPT).read_text(), re.M))
    except OSError:
        return False


def _hermes_history_binding(session, *, session_created=None, tools_generation=None, include_activity=False,
                            include_decode=False):
    return hermes_history.history_binding(RUNTIME_DIR, Path(HOOKS_DIR).parent, session,
                                         _resume_registration(session, {'hermes'}),
                                         session_created=session_created, tools_generation=tools_generation,
                                         include_activity=include_activity, include_decode=include_decode)


def _native_resume_material(session, program, *, allow_active=False):
    registration = _resume_registration(session, {program})
    if registration is None:
        raise _ResumeCapabilityError('registration_missing', 'Native registration is unavailable')
    module = _child_resume_module()
    try:
        state = module.inspect_retained(Path(RUNTIME_DIR), session,
            agent_id=registration['agent_id'], project_key=registration['project_key'], program=program,
            allow_active=allow_active)
        document = module.native_resume_input(Path(RUNTIME_DIR), state)
        module.native_tools_selection(Path(RUNTIME_DIR), state, document)
    except module.ResumeStateError as error:
        raise _ResumeCapabilityError(error.code, str(error)) from None
    except (OSError, ValueError, TypeError):
        raise _ResumeCapabilityError('config_unrestorable', 'Native resume material is unavailable') from None
    if not _native_resume_launcher_ready():
        raise _ResumeCapabilityError('cli_missing', 'Native resume launcher is unavailable')
    return registration, state, document


def _resume_child_tools():
    # Dashboard-only updates can run with an older (or minimal) hooks payload.
    try:
        return _child_tools_module()
    except RuntimeError:
        return None


def _resume_tools_use_interop(tools):
    uses_interop = getattr(_resume_child_tools(), "needs_windows_interop", None)
    if uses_interop:
        return uses_interop(tools)
    selection = (tools or {}).get("tools", {})
    return (bool(selection.get("screen")) or "browser" in selection
            or selection.get("browser_mode") in {"ego", "personal"})


def _resume_ego_shell_environment(tools, *, keep_interop=False):
    # Dashboard-only updates must be able to run this without installed hooks.
    scrub = '''if [ -n "${AGENTSTACK_EGO_SHIM_DIR:-}" ]; then
    _ags_trim_ego_path() (
        while [ "$1" != / ]; do
            case "$1" in
                */.) set -- "${1%/.}" ;;
                */) set -- "${1%/}" ;;
                *) break ;;
            esac
            [ -n "$1" ] || set -- /
        done
        printf '%s' "$1"
    );
    _ags_ego_marker=$(_ags_trim_ego_path "$AGENTSTACK_EGO_SHIM_DIR");
    _ags_ego_rest="${PATH-}:" _ags_ego_clean='' _ags_ego_sep='';
    while [ -n "$_ags_ego_rest" ]; do
        _ags_ego_entry="${_ags_ego_rest%%:*}" _ags_ego_rest="${_ags_ego_rest#*:}";
        if [ "$(_ags_trim_ego_path "${_ags_ego_entry:-.}")" = "$_ags_ego_marker" ] ||
            [ "${_ags_ego_entry:-.}" -ef "$AGENTSTACK_EGO_SHIM_DIR" ]; then continue; fi;
        _ags_ego_clean="$_ags_ego_clean$_ags_ego_sep$_ags_ego_entry" _ags_ego_sep=:;
    done;
    export PATH="$_ags_ego_clean";
    unset _ags_ego_marker _ags_ego_rest _ags_ego_clean _ags_ego_sep _ags_ego_entry;
    unset -f _ags_trim_ego_path;
fi; unset AGENTSTACK_EGO_SHIM_DIR; '''
    if not (keep_interop or _resume_tools_use_interop(tools)):
        scrub += "unset WSL_INTEROP; "
    return scrub


def _resume_windows_interop(environment, tools, *, keep_interop=False):
    if _is_wsl() and (keep_interop or _resume_tools_use_interop(tools)):
        if interop := _screen_http().wsl_launch_interop():
            environment["WSL_INTEROP"] = interop


def _defer_permission_resume(module, session, generation, sid, launch):
    if generation and hasattr(module, 'defer_tools_confirmation'):
        try:
            module.defer_tools_confirmation(Path(RUNTIME_DIR), session, generation, sid,
                                            launch.get('tmux_identity', ''))
        except (OSError, ValueError):
            # An uncertain live launch must never enter startup rollback.
            return


def _confirm_late_resume(directory, name, registration, state):
    program = state['program']
    if program not in ('dsh', 'hermes', 'antigravity'):
        return False
    generation = state['tools_change_generation']
    saved = _card_private_mapping(directory / f'.{name}.tools-change.json', limit=16384)
    proof = saved.get('confirmation')
    if (saved.get('phase') != 'ready' or saved.get('generation') != generation
            or not isinstance(proof, dict)):
        return False
    sid, identity = proof.get('sid'), proof.get('tmux')
    if not isinstance(sid, str) or not _PERMISSION_HISTORY_ID.fullmatch(sid) or not isinstance(identity, str):
        return False
    try:
        if program == 'antigravity':
            confirmed = _await_gemini_permission_resume(name, registration, sid, identity, generation, once=True)
        else:
            confirmed = _await_native_permission_resume(name, program, sid, identity, generation, once=True)
        if not confirmed:
            return False
        _child_resume_module().finish_tools_change(directory.parent, name, generation, commit=True, confirmation=proof)
        _invalidate_resume_capability_cache(name)
        return True
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return False


def _await_native_permission_resume(session, program, sid, identity, generation, *, timeout=30, once=False):
    if not re.fullmatch(r"\$\d+\|[1-9]\d*\|[1-9]\d*", identity):
        return False
    target, created, _pid = identity.split('|')
    deadline = time.monotonic() + timeout
    while once or time.monotonic() < deadline:
        observed = _tmux(['display-message', '-t', target, '-p',
                          '#{session_name}|#{session_id}|#{session_created}|#{pid}']).strip()
        if observed != f'{session}|{identity}':
            return False
        if program == 'dsh':
            history = _dsh_history_binding(session, session_created=int(created))
        else:
            history = _hermes_history_binding(session, session_created=int(created), tools_generation=generation)
        if history.get('history_binding') == 'bound' and history.get('history_session_id') == sid:
            pane = _tmux(['capture-pane', '-p', '-t', target, '-S', '-120'])
            if harness_activity.parse_activity(pane, program) == 'wait':
                # Hermes can retain the old callback even for a successful
                # resume. Its TUI prints the loaded ID after the resume glyph.
                if program == 'dsh' or re.search(rf'^\s*↻[^\n]*?\s{re.escape(sid)}(?:[ \t]|$)',
                                                 pane, re.MULTILINE):
                    return True
        if once:
            return False
        time.sleep(0.25)
    return False


def _native_prepare_options(launcher, state, document, tools, *, child_sandbox, ego_resume):
    """Check the same saved terminal policy before exit and before native resume."""
    options = {'child_sandbox': child_sandbox}
    try:
        inspect.signature(launcher.prepare_resume).bind_partial(**options)
    except (TypeError, ValueError):
        # Dashboard-only updates can still resume non-ego launches with older hooks.
        options = {}
    if ego_resume:
        check = getattr(launcher, 'check_ego_resume', None)
        if not options or check is None:
            raise ValueError('Update the installed hooks to resume a WSL2 ego lite launch.')
        check({**document, 'parent_agent': state.get('parent_agent')}, tools, **options)
    return options


def _do_resume_native(session, program, *, open_terminal=None, replace_husk=False,
                      expected_history_session_id=None, confirmed_history=None, confirmed_husk=None):
    started = mail_changed = was_retired = False
    registration = None
    try:
        module = _child_resume_module()
        registration, state, document = _native_resume_material(session, program)
        if confirmed_history is not None and document['resume_session_id'] != confirmed_history:
            return _resume_target_changed()
        if expected_history_session_id is not None and document['resume_session_id'] != expected_history_session_id:
            raise _ResumeCapabilityError('identity_mismatch', _PERMISSION_HISTORY_UNVERIFIED)
        tools = module.native_tools_selection(Path(RUNTIME_DIR), state, document)
        ego_resume = (tools['tools'].get('browser_mode') == 'ego'
                      and getattr(_resume_child_tools(), 'ego_on_wsl', _is_wsl)())
        launcher = _standard_catalog_module().thin_launcher()
        child_sandbox = _child_sandbox_mode()
        try:
            prepare_options = _native_prepare_options(
                launcher, state, document, tools, child_sandbox=child_sandbox, ego_resume=ego_resume)
        except (OSError, ValueError) as exc:
            raise _ResumeCapabilityError('config_unrestorable', str(exc)) from None
        module.begin_resume(Path(RUNTIME_DIR), session, agent_id=registration['agent_id'],
                            project_key=registration['project_key'], program=program)
        started = True
        launcher.prepare_resume(Path(RUNTIME_DIR), session, **prepare_options)
        # Reuse existing-owner authentication; never create a replacement identity.
        registration = {**registration, 'model': document['model']}
        was_retired = _register_claude_resume(session, registration, state['registration_token'])
        mail_changed = True
        _set_claude_mail_retired(session, registration, retired=False)
        environment = {
            'AGENTSTACK_HOME': str(Path(HOOKS_DIR).parent), 'AGENTSTACK_RUNTIME_DIR': RUNTIME_DIR,
            'AGENTSTACK_HOOKS_DIR': HOOKS_DIR, 'AGENTSTACK_PROJECT_KEY': registration['project_key'],
            'AGENTSTACK_PORT': str(PORT),
            'AGENTSTACK_MCP_URL': _env_text('AGENTSTACK_MCP_URL', 'http://127.0.0.1:18765/mcp'),
            'AGENTSTACK_MAIL_ENV': MAIL_ENV_PATH, 'AGENTSTACK_MAIL_HTTP_BEARER_MODE': MAIL_HTTP_BEARER_MODE,
            'AGENT_NAME': session, 'AGENTSTACK_RESERVED_IDENTITY': '1',
            'AGENTSTACK_CHILD_SANDBOX': child_sandbox,
        }
        if agent_card.parent_name(state.get('parent_agent'), session):
            environment['PARENT_AGENT'] = state['parent_agent']
        _resume_windows_interop(environment, tools)
        for key in ('AGENTSTACK_PYTHON', 'AGENTSTACK_SCREEN_PYTHON'):
            if os.environ.get(key):
                environment[key] = os.environ[key]
        generation = module.tools_change_generation()
        if generation:
            environment['AGENTSTACK_TOOLS_CHANGE_GENERATION'] = generation
        command = _resume_ego_shell_environment(tools) + shlex.join(['/bin/bash', SPAWN_SCRIPT, '--resume-native', session])
        verify_resume = ego_resume or expected_history_session_id is not None
        launch_options = {'include_identity': True} if verify_resume else {}
        if confirmed_husk is not None:
            launch_options['expected_husk'] = confirmed_husk
        launched = _launch_claude_resume_tmux(
            ['tmux', 'new-session', '-A', '-s', session, '-c', document['cwd'],
             *[arg for key, value in environment.items() for arg in ('-e', key + '=' + value)],
             _login_shell(), '-lic', command], title=session,
            open_terminal=open_terminal, replace_husk=replace_husk, **launch_options)
        if not launched.get('ok'):
            raise _ResumeCapabilityError('config_unrestorable', 'Native resume startup failed')
        if verify_resume and not _await_native_permission_resume(
                session, program, document['resume_session_id'], launched.get('tmux_identity', ''), generation):
            if _child_session_live(session, module.boot_time()) is not False:
                _defer_permission_resume(module, session, generation, document['resume_session_id'], launched)
                return {'ok': False, 'error': 'Could not confirm the conversation resumed; check its terminal',
                        'resume_confirmation_pending': True}
            raise _ResumeCapabilityError('config_unrestorable', 'Native resume stopped before it was confirmed')
    except Exception as error:
        result = {'ok': False, 'resume_capability': getattr(error, 'code', 'config_unrestorable'),
                  'error': 'Native resume prerequisites or startup could not be confirmed'}
        if isinstance(error, _ResumeCapabilityError):
            result['error'] = str(error)
        if started:
            try:
                module.cancel_resume(Path(RUNTIME_DIR), session, agent_id=registration['agent_id'],
                                     project_key=registration['project_key'])
            except Exception:
                result['rollback_errors'] = ['Native retained state could not be restored']
        if mail_changed and was_retired:
            _rollback_claude_mail(session, registration, result)
        return result
    _invalidate_resume_capability_cache(session)
    return {'ok': True, 'action': 'resumed', 'resume_capability': 'ready',
            'terminal': launched.get('adapter'),
            **({'warning': launched['warning']} if launched.get('warning') else {})}


def _load_gemini_interactive(path):
    return _runtime_runpy.run_path(path, init_globals={
        "_load_code": _gemini_code,
        "child_resume": _child_resume_module(), "child_tools": _child_tools_module()})


@functools.lru_cache(maxsize=4)
def _cached_gemini_code(path, version, loader):
    return loader(path)


def _gemini_code(path, loader):
    # Share only code across roster rows. Re-read scope and workspace data on every check.
    version = file_version(path, follow_symlinks=True)
    return loader(path) if version is None else _cached_gemini_code(path, version, loader)


def _gemini_interactive_module(path):
    return _gemini_code(path, _load_gemini_interactive)


def _gemini_resume_material(session, *, live=None, allow_cached_screen=False, read_saved_sid=None):
    module = _child_resume_module()
    runtime = Path(RUNTIME_DIR)
    helper = Path(HOOKS_DIR) / "gemini_interactive.py"
    registration = _resume_registration(session, {"antigravity"})
    if not (sys.platform == "darwin" or _is_wsl()) or not registration or not helper.is_file():
        raise _ResumeCapabilityError("unsupported_provider", "Managed Antigravity resume is unavailable")
    try:
        state = module.inspect_retained(runtime, session, agent_id=registration["agent_id"],
                                        project_key=registration["project_key"], program="antigravity",
                                        allow_active=bool(live))
        if not state.get("gemini_launch"):
            raise _ResumeCapabilityError("unsupported_provider", "No managed Antigravity launch was recorded")
        interactive = _gemini_interactive_module(str(helper))
        parent = interactive["launch_parent"](state)
        cwd = interactive["validate_plan"](state["gemini_launch"])
        if live:
            actual_parent = _card_session_env(session, live, "PARENT_AGENT", live.get("parent_agent"))
            if actual_parent and actual_parent != parent:
                raise _ResumeCapabilityError("identity_mismatch", "The agent's parent changed")
            binding = agy_history.binding(runtime, session, registration, live)
            sid = binding.get("history_session_id") if binding.get("history_binding") == "bound" else None
        elif read_saved_sid is not None:
            sid = read_saved_sid()
        else:
            sid = interactive["saved_conversation"](runtime, session, registration)
        changed = interactive["permission_selection"](runtime, state, sid) if sid else None
    except module.ResumeStateError as exc:
        raise _ResumeCapabilityError(exc.code, str(exc)) from None
    except _ResumeCapabilityError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        raise _ResumeCapabilityError("config_unrestorable", "Antigravity launch settings are unavailable") from None
    plan = state["gemini_launch"]
    if interactive["uses_launch_config"](plan):
        try:
            if changed:
                interactive["validate_permission_selection"](
                    runtime, state, changed["selection"],
                    allow_cached=allow_cached_screen)
            else:
                interactive["validate_launch_config"](plan)
        except ValueError as exc:
            raise _ResumeCapabilityError("config_unrestorable", str(exc)) from None
    if not isinstance(sid, str) or not re.fullmatch(
            r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", sid):
        raise _ResumeCapabilityError("no_history", "Antigravity conversation could not be verified")
    return registration, state, helper, cwd, sid


def _await_gemini_permission_resume(session, registration, sid, identity, generation, *, timeout=30, once=False):
    if not re.fullmatch(r"\$\d+\|[1-9]\d*\|[1-9]\d*", identity):
        return False
    target, created, pid = identity.split("|")
    launch = {"session_id": target, "created": int(created), "tmux_pid": int(pid)}
    deadline = time.monotonic() + timeout
    while once or time.monotonic() < deadline:
        observed = _tmux(["display-message", "-t", target, "-p",
                          "#{session_name}|#{session_id}|#{session_created}|#{pid}"]).strip()
        if observed != f"{session}|{identity}":
            return False
        ready = _card_private_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{session}.agy-status.startup")
        if (ready.get("tmux") == observed and ready.get("conversation") == sid
                and ready.get("generation") == generation):
            if ready.get("error"):
                return False
            if ready.get("ready") is True:
                history = agy_history.binding(RUNTIME_DIR, session, registration, launch)
                return history.get("history_binding") == "bound" and history.get("history_session_id") == sid
        if once:
            return False
        time.sleep(0.25)
    return False


def _do_resume_gemini(session, *, open_terminal=None, replace_husk=False, expected_history_session_id=None,
                      permission_husk=None, confirmed_history=None):
    module = _child_resume_module()
    runtime = Path(RUNTIME_DIR)
    started = mail_changed = was_retired = False
    try:
        registration, state, helper, cwd, sid = _gemini_resume_material(session)
        if confirmed_history is not None and sid != confirmed_history:
            return _resume_target_changed()
        if expected_history_session_id is not None and sid != expected_history_session_id:
            raise _ResumeCapabilityError("identity_mismatch", _PERMISSION_HISTORY_UNVERIFIED)
        plan = state["gemini_launch"]
        standalone = plan.get("standalone") is True
        tools = _child_tools_module()
        spec = None
        if _is_wsl() and tools.ego_on_wsl():
            interactive = _gemini_interactive_module(str(helper))
            changed = interactive["permission_selection"](runtime, state, sid)
            spec = changed["selection"] if changed else interactive["_tool_selection"](plan)
            if spec["tools"].get("browser_mode") == "ego":
                install_home = str(Path(HOOKS_DIR).parent) if standalone else None
                sandbox = _ego_launch_sandboxes(standalone=standalone, install_home=install_home)["antigravity"]
                try:
                    tools.check_ego_launch(spec, provider="antigravity", sandbox=sandbox,
                                           standalone=standalone, managed_resume=True)
                except (OSError, ValueError) as exc:
                    raise _ResumeCapabilityError("config_unrestorable", str(exc)) from None
        owner_id = registration["agent_id"]
        project = registration["project_key"]
        module.begin_resume(runtime, session, agent_id=owner_id, project_key=project,
                            program="antigravity")
        started = True
        auth = _mcp_call("register_agent", {
            "existing_agent_id": owner_id, "project_key": project, "name": session,
            "program": "antigravity", "model": plan["model"],
            "registration_token": state["registration_token"],
        })
        data = auth.get("data") or {}
        if (not auth.get("ok") or data.get("id") != owner_id or data.get("name") != session
                or data.get("program") != "antigravity"):
            raise _ResumeCapabilityError("credential_missing", "Antigravity owner authentication failed")
        was_retired = bool(data.get("retired_at"))
        _set_claude_mail_retired(session, registration, retired=False)
        mail_changed = True
        environment = {
            "AGENTSTACK_HOME": str(Path(HOOKS_DIR).parent), "AGENTSTACK_HOOKS_DIR": HOOKS_DIR,
            "AGENTSTACK_WORKTREE_ROOT": _worktree_root(),
            "AGENTSTACK_RUNTIME_DIR": RUNTIME_DIR, "AGENTSTACK_PROJECT_KEY": project,
            **({"AGENTSTACK_PORT": str(PORT)} if (standalone
                or state["gemini_launch"].get("worktree") is False
                or expected_history_session_id is not None or module.tools_record_path(runtime, session).is_file()) else {}),
            "AGENTSTACK_MCP_URL": _env_text("AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"),
            "AGENTSTACK_MAIL_ENV": MAIL_ENV_PATH, "AGENTSTACK_MAIL_HTTP_BEARER_MODE": MAIL_HTTP_BEARER_MODE,
            "AGENT_NAME": session, "PARENT_AGENT": state.get("parent_agent", ""),
            "AGENTSTACK_RESERVED_IDENTITY": "1", "AGENTSTACK_GEMINI_INTERACTIVE": "1",
        }
        if standalone:
            # Match the preregistered adapter's env.sh fallback and override
            # any stale standalone setting in the tmux server environment.
            install_home = str(Path(HOOKS_DIR).parent)
            environment["AGENTSTACK_CHILD_SANDBOX"] = codex_models.read_launcher_setting(
                "AGENTSTACK_CHILD_SANDBOX", install_home=install_home
            ) or "off"
            environment["AGENTSTACK_GEMINI_STANDALONE_SANDBOX"] = codex_models.read_launcher_setting(
                "AGENTSTACK_GEMINI_STANDALONE_SANDBOX", install_home=install_home
            )
        else:
            environment["AGENTSTACK_CHILD_SANDBOX"] = _child_sandbox_mode()
        generation = module.tools_change_generation()
        if generation:
            environment["AGENTSTACK_TOOLS_CHANGE_GENERATION"] = generation
        if os.environ.get("AGENTSTACK_SCREEN_PYTHON"):
            environment["AGENTSTACK_SCREEN_PYTHON"] = os.environ["AGENTSTACK_SCREEN_PYTHON"]
        if node := os.environ.get("AGENTSTACK_DSH_NODE"):
            environment["AGENTSTACK_DSH_NODE"] = node
        _resume_windows_interop(environment, spec)
        context = Path(HOOKS_DIR) / "project-context.sh"
        command = (
            ". " + shlex.quote(str(context)) + ' && agentstack_apply_workspace_context "$PWD" "$AGENTSTACK_PROJECT_KEY" || exit 1; '
            + _resume_ego_shell_environment(spec) + 'exec '
            + shlex.join([state["gemini_launch"]["python"], str(helper), "run", "--conversation", sid])
        )
        verify_permission = expected_history_session_id is not None
        launch_options = {"include_identity": True} if verify_permission else {}
        if permission_husk:
            launch_options["expected_husk"] = permission_husk
        launched = _launch_claude_resume_tmux(
            ["tmux", "new-session", "-A", "-s", session, "-c", str(cwd),
             *[value for key, item in environment.items() for value in ("-e", key + "=" + item)],
             # The launcher prepends the wait gate to the Bash command. Split
             # argv keeps tmux from running it through the user's default shell.
             "/bin/bash", "-c", command],
            title=session, open_terminal=open_terminal, replace_husk=replace_husk, **launch_options)
        if not launched.get("ok"):
            raise _ResumeCapabilityError("config_unrestorable", "Antigravity tmux resume could not be started")
        if verify_permission and not _await_gemini_permission_resume(
                session, registration, sid, launched.get("tmux_identity", ""), generation):
            if _child_session_live(session, module.boot_time()) is not False:
                _defer_permission_resume(module, session, generation, sid, launched)
                return {"ok": False, "error": "Could not confirm the Antigravity conversation resumed; check its terminal",
                        "resume_confirmation_pending": True}
            raise _ResumeCapabilityError("config_unrestorable", "Antigravity stopped before resume was confirmed")
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result = _resume_unavailable(getattr(exc, "code", "config_unrestorable"))
        if isinstance(exc, _ResumeCapabilityError):
            result["error"] = str(exc)
        if started:
            try:
                module.cancel_resume(runtime, session, agent_id=owner_id, project_key=project)
            except (OSError, ValueError):
                result.setdefault("rollback_errors", []).append("Antigravity retained state could not be restored")
        if mail_changed and was_retired:
            try:
                _set_claude_mail_retired(session, registration, retired=True)
            except (OSError, ValueError):
                result.setdefault("rollback_errors", []).append("Antigravity Mail retirement could not be restored")
        return result
    _invalidate_resume_capability_cache(session)
    return {"ok": True, "action": "resumed", "resume_capability": "ready", "terminal": launched.get("adapter")}


def _resume_capability(
    session: str,
    program: str,
    *,
    category: str,
    verify_transcript: bool = True,
    open_terminal: bool | None = None,
    terminal_adapter=None,
    read_conversation_reason=None,
    read_claude_path=None,
    read_claude_settings=None,
    read_transcript_cwd=None,
    codex_history=None,
    codex_meta=None,
    read_codex_available=None,
    read_codex_child_home=None,
    read_antigravity_sid=None,
) -> str:
    """Return the fixed reason code shared by every dashboard resume surface.

    This function is read-only.  `/api/jump` calls it again immediately before
    any husk is killed or terminal process is opened, so stale UI state never
    becomes authority for a resume.
    """

    if category not in _RESUME_CATEGORIES:
        return "not_required"
    if not _valid(session):
        return "invalid_identity"
    normalized_program = (program or "").strip().lower()
    if (
        normalized_program == "codex-app"
    ):
        return "unsupported_provider"
    if not (
        normalized_program.startswith("claude")
        or normalized_program.startswith("antigravity")
        or normalized_program in _CODEX_PROGRAMS
        or normalized_program in harness_runtime.HARNESSES
    ):
        if _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        return "unsupported_provider"
    if _resume_opens_terminal(open_terminal) and (terminal_adapter or _terminal_adapter)() == "none":
        if _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        return "terminal_unavailable"

    if normalized_program.startswith("antigravity"):
        try:
            # Display forecast: it may reuse the interpreter probe. The actual
            # resume below calls _gemini_resume_material without this flag.
            options = {} if read_antigravity_sid is None else {"read_saved_sid": read_antigravity_sid}
            _gemini_resume_material(session, allow_cached_screen=True, **options)
        except _ResumeCapabilityError as exc:
            return exc.code
        return "ready"

    if normalized_program in harness_runtime.HARNESSES:
        try:
            _native_resume_material(session, normalized_program)
        except _ResumeCapabilityError as error:
            return error.code
        return 'ready'

    if normalized_program.startswith("claude"):
        conversation_reason = read_conversation_reason or _claude_conversation_reason
        if _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        if not verify_transcript:
            try:
                _, reason = conversation_reason(session)
                if not reason:
                    _claude_resume_material(session)
            except _ResumeCapabilityError as exc:
                return exc.code
        if verify_transcript:
            path = _transcript_path(session)
        else:
            resolved, path, _catalog_key = (read_claude_path or _cached_claude_transcript_path)(session)
            if not resolved:
                if not os.path.exists(ABS_CLAUDE):
                    return "cli_missing"
                return "verification_required"
        if not path:
            return "no_history"
        sid = os.path.basename(path)[:-6] if path.endswith(".jsonl") else ""
        if not re.fullmatch(r"[0-9A-Fa-f-]{8,}", sid):
            return "no_history"
        if not (read_transcript_cwd or _transcript_cwd)(path):
            return "cwd_missing"
        if not os.path.exists(ABS_CLAUDE):
            return "cli_missing"
        try:
            _, reason = conversation_reason(session)
            if not reason:
                _claude_resume_material(session)
        except _ResumeCapabilityError as exc:
            return exc.code
        if not reason:
            tools_code = _claude_resume_tools_capability(session, sid, path, read_settings=read_claude_settings)
            if tools_code:
                return tools_code
        return "ready"

    if codex_history is None:
        path = _codex_transcript_path(session)
    else:
        path = codex_history.get("transcript_path") if codex_history.get("history_binding") == "bound" else None
    if not path:
        if codex_history is None:
            reason = _codex_resume_history_reason(session)
        else:
            code = codex_history.get("history_binding_reason_code")
            reason = code if code in {"zstd_unavailable", "compressed_history_invalid"} else "no_history"
        if reason == "no_history" and _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        return reason
    sid, cwd = _codex_meta(path) if codex_meta is None else codex_meta
    if not sid or not re.fullmatch(r"[0-9A-Fa-f-]{8,}", sid):
        return "no_history"
    if not cwd:
        return "cwd_missing"
    registration = _codex_registration(session)
    if registration is None:
        return "registration_missing"
    provenance, provenance_error = _codex_resume_provenance(
        session,
        registration=registration,
        transcript_path=path,
    )
    if provenance_error:
        if provenance_error == "provenance_missing" and _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        return provenance_error
    launch_origin = provenance.get("launch_origin") if provenance else None
    if launch_origin == "child":
        if _incomplete_legacy_resume_state(session, normalized_program):
            return "legacy_state_incomplete"
        try:
            child_home, child_profile, _ = (read_codex_child_home or _codex_resume_child_home)(
                session, registration
            )
        except _ResumeCapabilityError as exc:
            return exc.code
        except ValueError:
            # A new validation branch must fail closed until it receives an
            # explicit stable code; never classify it from mutable message text.
            return "config_unrestorable"
        if not child_home or child_profile not in _CODEX_MCP_PROFILES:
            return "config_unrestorable"
    elif launch_origin == "standalone":
        try:
            _validate_codex_standalone_credential(session)
        except _ResumeCapabilityError as exc:
            return exc.code
    else:
        return "provenance_missing"
    install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
    if not (read_codex_available or _codex_resume_available)(install_home):
        return "cli_missing"
    return "ready"


def _codex_resume_available(install_home: str) -> bool:
    return os.path.isfile(os.path.join(install_home, "bin", "agentstack-codex-bootstrap")) and bool(
        shutil.which("codex")
        or (codex_models.read_launcher_setting("AGENTSTACK_CODEX_BIN", install_home=install_home)
            and codex_models.resolve_launcher().binary)
    )


def _resume_capability_for_row(
    session: str, program: str, *, category: str, fresh_inputs=None,
) -> str:
    """Short-lived display cache around the authoritative predicate.

    DECK and NETWORK poll independently, so uncached ALL views repeated every
    transcript/index/private-file check twice per interval.  The action API
    deliberately bypasses this cache and calls ``_resume_capability`` itself.
    """
    if fresh_inputs is not None:
        return _resume_capability(session, program, category=category, verify_transcript=False, **fresh_inputs)

    normalized_program = (program or "").strip().lower()
    transcript_catalog_key = (
        _claude_transcript_catalog_key()
        if normalized_program.startswith("claude")
        else None
    )
    key = (session, normalized_program, category, transcript_catalog_key)
    now = time.monotonic()
    with _RESUME_CAPABILITY_CACHE_LOCK:
        hit = _RESUME_CAPABILITY_CACHE.get(key)
        if hit and now - hit[0] < _RESUME_CAPABILITY_CACHE_TTL:
            return hit[1]

    capability = _resume_capability(
        session,
        program,
        category=category,
        verify_transcript=False,
    )
    with _RESUME_CAPABILITY_CACHE_LOCK:
        if len(_RESUME_CAPABILITY_CACHE) >= _RESUME_CAPABILITY_CACHE_MAX:
            expired = [
                cache_key
                for cache_key, (stored_at, _value) in (
                    _RESUME_CAPABILITY_CACHE.items()
                )
                if now - stored_at >= _RESUME_CAPABILITY_CACHE_TTL
            ]
            for cache_key in expired:
                _RESUME_CAPABILITY_CACHE.pop(cache_key, None)
            if len(_RESUME_CAPABILITY_CACHE) >= _RESUME_CAPABILITY_CACHE_MAX:
                oldest = min(
                    _RESUME_CAPABILITY_CACHE,
                    key=lambda cache_key: _RESUME_CAPABILITY_CACHE[cache_key][0],
                )
                _RESUME_CAPABILITY_CACHE.pop(oldest, None)
        _RESUME_CAPABILITY_CACHE[key] = (now, capability)
    return capability


def _resume_unavailable(capability: str) -> dict:
    return {
        "ok": False,
        "error": RESUME_CAPABILITY_MESSAGES.get(
            capability, "Resume prerequisites could not be verified."
        ),
        "resume_capability": capability,
    }


def _rebuild_codex_child_home(
    session: str, registration: dict, child_home: str, mcp_profile: str,
    work_dir: str = "", *, codex_bin: str = "",
) -> None:
    """Recreate the isolated home from current user config, never a snapshot."""

    helper = _child_resume_helper_path()
    install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
    source_home = os.path.expanduser(
        os.environ.get("CODEX_HOME", "").strip() or "~/.codex"
    )
    runner = os.path.expanduser(
        os.environ.get("AGENTSTACK_MCP_PROXY", "").strip()
        or os.path.join(
            install_home,
            "integrations",
            "codex_app",
            "plugin",
            "scripts",
            "run-mcp.sh",
        )
    )
    token_key = re.sub(r"[^A-Za-z0-9_.-]", "_", session)
    token_file = os.path.join(RUNTIME_DIR, f"agent_token_{token_key}")
    command = [
        os.environ.get("AGENTSTACK_PYTHON", "").strip() or sys.executable,
        helper,
        "build-home",
        "--runtime-dir",
        RUNTIME_DIR,
        "--home",
        child_home,
        "--source",
        source_home,
        "--runner",
        runner,
        "--child",
        session,
        "--project-key",
        registration["project_key"],
        "--token-file",
        token_file,
        "--mcp-url",
        _env_text("AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"),
        "--mail-env",
        MAIL_ENV_PATH,
        "--bearer-mode",
        MAIL_HTTP_BEARER_MODE,
        "--python-bin",
        os.environ.get("AGENTSTACK_PYTHON", "").strip(),
        "--mcp-profile",
        mcp_profile,
        "--overlay",
        os.environ.get("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "").strip(),
        # A child in a git worktree keeps the hook trust given to its source.
        "--work-dir",
        work_dir,
        "--screen-generation",
        secrets.token_hex(16),
    ]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=30, check=False,
            env={**os.environ, "AGENTSTACK_TOOLS_CHANGE_GENERATION": _child_resume_module().tools_change_generation(),
                 **({"AGENTSTACK_CODEX_BIN": codex_bin} if codex_bin else {})},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _ResumeCapabilityError(
            "config_unrestorable", "Codex child home could not be regenerated"
        ) from exc
    if result.returncode != 0 or not os.path.isfile(
        os.path.join(child_home, "config.toml")
    ):
        raise _ResumeCapabilityError(
            "config_unrestorable", "Codex child home could not be regenerated"
        )


_CODEX_PERMISSION_START_TIMEOUT = 15.0


def _await_codex_permission_resume(session, registration, sid, tmux_identity, *, timeout=None, require_fresh_receipt=False):
    """Confirm this newly created pane through existing binding and prompt evidence."""
    if not re.fullmatch(r"\$\d+\|[1-9]\d*\|[1-9]\d*", tmux_identity):
        return False
    target, created, _pid = tmux_identity.split("|")
    deadline = time.monotonic() + (_CODEX_PERMISSION_START_TIMEOUT if timeout is None else timeout)
    launch_file = pathlib.Path(CODEX_LAUNCH_DIR) / f"{registration['agent_id']}.json"
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            present = _tmux_run(["has-session", "-t", target], capture_output=True,
                                text=True, timeout=min(remaining, 2))
            if present.returncode and "can't find session" in (present.stderr or ""):
                return False
            launch = _card_private_mapping(launch_file)
            expected_at = launch.get("expected_at")
            if (present.returncode == 0 and launch.get("launch_kind") == "resume"
                    and launch.get("launch_origin") == "child"
                    and all(launch.get(key) == registration[key] for key in ("agent_id", "project_key", "program"))
                    and launch.get("agent_name") == session
                    and launch.get("resume_session_id") == sid
                    and type(expected_at) in (int, float) and expected_at >= int(created)):
                path = _codex_transcript_path(session)
                remaining = deadline - time.monotonic()
                if path and _codex_meta(path)[0] == sid and remaining > 0:
                    if require_fresh_receipt:
                        receipt = _card_private_mapping(Path(SESSION_INDEX_DIR) / f"{registration['agent_id']}.json")
                        if (receipt.get("launch_id") != launch.get("launch_id")
                                or receipt.get("launch_origin") != "child"
                                or receipt.get("codex_mcp_profile") != launch.get("codex_mcp_profile")):
                            time.sleep(min(remaining, 0.25))
                            continue
                    pane = _tmux_run(["capture-pane", "-p", "-t", target], capture_output=True,
                                     text=True, timeout=min(remaining, 2))
                    if (pane.returncode == 0
                            and (compact_refusal(compact_readiness(pane.stdout or "", "codex")) is None
                                 or terminal_state.codex_conversation_open(pane.stdout or ""))
                            and _card_private_mapping(launch_file) == launch
                            and time.monotonic() <= deadline):
                        return True
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
            pass
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(remaining, 0.25))
    return False


def _unconfirmed_codex_permission_resume(session, registration, tmux_identity):
    result = {"ok": False, "error": "Could not confirm Codex resumed"}
    module = _child_resume_module()
    if re.fullmatch(r"\$\d+\|[1-9]\d*\|[1-9]\d*", tmux_identity):
        target = tmux_identity.split("|", 1)[0]
        observed = _tmux(["display-message", "-t", target, "-p",
                          "#{session_name}|#{session_id}|#{session_created}|#{pid}"]).strip()
        if observed == f"{session}|{tmux_identity}":
            try:
                _tmux_run(["kill-session", "-t", target], capture_output=True, text=True, timeout=3)
            except (ValueError, OSError, RuntimeError, subprocess.SubprocessError):
                pass
    if _child_session_live(session, module.boot_time()) is not False:
        return {**result, "error": "Could not confirm Codex resumed or stopped; check its session",
                "resume_confirmation_pending": True}
    runtime = pathlib.Path(RUNTIME_DIR)
    state = _card_private_mapping(runtime / "child-agents" / f"{session}.json")
    if state.get("resume_in_progress_at") is not None:
        try:
            module.cancel_resume(runtime, session, agent_id=registration["agent_id"],
                                 project_key=registration["project_key"])
        except (ValueError, OSError):
            return {**result, "error": "Could not confirm Codex resumed; restore its retained state before retrying",
                    "resume_confirmation_pending": True}
        try:
            _set_claude_mail_retired(session, registration, retired=True)
        except _ResumeCapabilityError:
            result["warning"] = "Could not restore ORRERY Mail retirement"
    return result


def _do_resume_codex(session: str, *, open_terminal: bool | None = None,
                     expected_history_session_id: str | None = None,
                     permission_husk: str | None = None, confirmed_history: str | None = None,
                     confirmed_husk: str | None = None, launch_model: str | None = None) -> dict:
    """Codex agent を `codex resume <sid>` で tmux 再開する。

    rollout の先頭にある session_meta.payload の
    id=session_id / cwd=作業ディレクトリ。cx と同じ起動条件を再現する:
      - installed agentstack-codex-bootstrap を source（AGENT_NAME export + ORRERY Mail
        再登録 + mail-watcher 起動 + tmux リネーム）
      - launch_codex_workspace.sh と同じ writable scope / sandbox / approval
    project-scoped session index と rollout header の ID 一致で path を引き、
    時刻 / cwd / selfref の推測へ落ちない（_codex_transcript_path）。"""
    path = _codex_transcript_path(session)
    if not path:
        return _resume_unavailable(_codex_resume_history_reason(session))
    sid, cwd = _codex_meta(path)
    if confirmed_history is not None and sid != confirmed_history:
        return _resume_target_changed()
    if expected_history_session_id is not None and sid != expected_history_session_id:
        return {"ok": False, "error": "The child's conversation changed before resume"}
    if not sid or not re.fullmatch(r"[0-9A-Fa-f-]{8,}", sid):
        return {"ok": False, "error": f"Codex session id 不正: {sid}"}
    if not cwd:
        return {"ok": False,
                "error": "元の作業ディレクトリ(cwd)を特定できず再開できません"}
    registration = _codex_registration(session)
    if registration is None:
        return {"ok": False,
                "error": "Codex の正式な project/agent 登録を確認できず再開できません"}
    provenance, provenance_error = _codex_resume_provenance(
        session,
        registration=registration,
        transcript_path=path,
    )
    if provenance_error:
        return _resume_unavailable(provenance_error)
    launch_origin = provenance.get("launch_origin") if provenance else None
    adopting = False
    if launch_origin == "standalone":
        retained = _card_private_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{session}.json")
        if (retained.get("permission_adoption") == sid and retained.get("codex_standalone") is True
                and all(retained.get(key) == registration[key] for key in ("agent_id", "project_key", "program"))):
            launch_origin = "child"
            adopting = True
    if expected_history_session_id is not None and launch_origin != "child":
        return {"ok": False, "error": "The child's launch origin changed before resume"}
    child_home = ""
    child_profile = ""
    child_parent = ""
    ego_prefix = ""
    launch_tools = None
    install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
    codex_bin = (
        codex_models.resolve_launcher().binary
        if codex_models.read_launcher_setting("AGENTSTACK_CODEX_BIN", install_home=install_home)
        else ""
    )
    codex_cmd = shlex.quote(codex_bin) if codex_bin else "codex"
    try:
        if launch_origin == "child":
            child_home, child_profile, codex_standalone, child_state = _codex_resume_child_home(
                session, registration, with_state=True
            )
            child_parent = str(child_state.get("parent_agent") or "")
            launch_flags = _codex_child_launch_flags(
                [child_home], standalone=codex_standalone, cwd=cwd
            )
            selection = _resume_child_tools()
            read_record = getattr(selection, "read_codex_record", None)
            if read_record and getattr(selection, "ego_on_wsl", _is_wsl)():
                launch_tools = read_record(str(
                    _child_resume_module().tools_record_path(Path(RUNTIME_DIR), session)))
                if launch_tools and launch_tools["tools"].get("browser_mode") == "ego":
                    setup_ego = getattr(selection, "ego_shell_prefix", None)
                    if setup_ego is None:
                        raise ValueError("Update the installed hooks to resume a WSL2 ego lite launch.")
                    ego_prefix = setup_ego(
                        launch_tools, RUNTIME_DIR, provider="codex", sandbox=shlex.split(launch_flags)[1],
                        standalone=codex_standalone, managed_resume=True)
            _rebuild_codex_child_home(
                session, registration, child_home, child_profile, cwd or "",
                **({"codex_bin": codex_bin} if codex_bin else {}),
            )
        elif launch_origin == "standalone":
            _validate_codex_standalone_credential(session)
        else:
            return _resume_unavailable("provenance_missing")
    except _ResumeCapabilityError as exc:
        return _resume_unavailable(exc.code)
    except ValueError as exc:
        return {"ok": False, "error": f"Codex child 設定を確認できません: {exc}"}
    bootstrap = os.path.join(install_home, "bin", "agentstack-codex-bootstrap")
    if not os.path.isfile(bootstrap):
        return {
            "ok": False,
            "error": f"Codex resume bootstrap が見つかりません: {bootstrap}",
        }
    # The product bootstrap clears inherited launch pairs, re-registers the
    # reserved identity and persists a fresh launch generation.  `&&` is the
    # safety boundary: a bootstrap/prepare failure must not reach Codex exec.
    src = f'source {shlex.quote(bootstrap)} {shlex.quote(cwd)}'
    codex_path_setup = ""
    if codex_bin:
        helper = os.path.join(os.environ.get("AGENTSTACK_HOOKS_DIR", "") or HOOKS_DIR, "codex-bin.sh")
        codex_path_setup = (
            f'export AGENTSTACK_CODEX_BIN={codex_cmd}; '
            f'_ags_path="$(/bin/bash -c \'. "$1" && codex_launch_path "$2"\' _ {shlex.quote(helper)} {codex_cmd})" '
            '&& [ -n "$_ags_path" ] && export PATH="$_ags_path"; '
        )
    launch_prefix = (
        'export PATH="$HOME/.local/bin:$PATH"; '
        + codex_path_setup
        + _resume_ego_shell_environment(launch_tools)
        + f'export AGENT_NAME={shlex.quote(session)}; '
        'export AGENTSTACK_RESERVED_IDENTITY=1; '
        'export AGENTSTACK_CODEX_LAUNCH_KIND=resume; '
        f'export AGENTSTACK_CODEX_RESUME_SESSION_ID={shlex.quote(sid)}; '
        f'export AGENTSTACK_CODEX_LAUNCH_ORIGIN={shlex.quote(launch_origin)}; '
    )
    if launch_model:
        launch_prefix += f'export AGENTSTACK_CODEX_MODEL={shlex.quote(launch_model)}; '
        launch_flags += f' -m {shlex.quote(launch_model)}'
    if launch_origin == "child":
        generation = _child_resume_module().tools_change_generation()
        if generation:
            launch_prefix += f'export AGENTSTACK_TOOLS_CHANGE_GENERATION={shlex.quote(generation)}; '
        child_home_env = (
            f'export CODEX_HOME={shlex.quote(child_home)}; '
            f'export CODEX_SHARED_CODEX_DIR={shlex.quote(child_home)}; '
            f'export AGENTSTACK_CODEX_CHILD_MCP_PROFILE={shlex.quote(child_profile)}; '
        )
        cleanup = os.path.join(install_home, "hooks", "cleanup-child-agent.sh")
        discard_generated = " ".join(
            shlex.quote(part)
            for part in (
                os.environ.get("AGENTSTACK_PYTHON", "").strip() or sys.executable,
                _child_resume_helper_path(),
                "discard-generated",
                "--runtime-dir",
                RUNTIME_DIR,
                "--agent-name",
                session,
            )
        )
        resume_command = (
            f'env -u OPENAI_API_KEY {codex_cmd} resume {sid} '
            f'-C {shlex.quote(cwd)} {launch_flags}'
        )
        if ego_prefix:
            resume_command = f'({ego_prefix}{resume_command})'
        inner = (
            f'{launch_prefix}{child_home_env}'
            f'if {src}; then '
            f'{resume_command}; '
            'CODEX_STATUS=$?; '
            f'/bin/bash {shlex.quote(cleanup)}; CLEANUP_STATUS=$?; '
            '[[ "$CODEX_STATUS" -ne 0 ]] && exit "$CODEX_STATUS"; '
            'exit "$CLEANUP_STATUS"; '
            'else BOOTSTRAP_STATUS=$?; '
            f'{discard_generated} >/dev/null 2>&1 || true; '
            'exit "$BOOTSTRAP_STATUS"; fi'
        )
    else:
        inner = (
            f'{launch_prefix}{src} && '
            f'exec env -u OPENAI_API_KEY {codex_cmd} resume {sid} '
            f'-C {shlex.quote(cwd)} {_codex_child_launch_flags(child=False, cwd=cwd)}'
        )
    resume_environment = {
        "AGENT_NAME": session,
        "AGENTSTACK_HOME": install_home,
        "AGENTSTACK_RUNTIME_DIR": RUNTIME_DIR,
        "AGENTSTACK_PROJECT_KEY": registration["project_key"],
        "AGENTSTACK_HOOKS_DIR": os.path.join(install_home, "hooks"),
        "AGENTSTACK_MCP_URL": _env_text(
            "AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"
        ),
        "AGENTSTACK_MAIL_ENV": MAIL_ENV_PATH,
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE": MAIL_HTTP_BEARER_MODE,
        "AGENTSTACK_MANAGED_AGENTS_FILE": _env_path(
            "AGENTSTACK_MANAGED_AGENTS_FILE",
            os.path.join(RUNTIME_DIR, "managed_agents.txt"),
        ),
        "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS": _env_text(
            "AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30"
        ),
    }
    if launch_origin == "child":
        # The session env binds the pane to this child's Mail registration.
        resume_environment["PARENT_AGENT"] = child_parent
    configured_python = os.environ.get("AGENTSTACK_PYTHON", "").strip()
    if configured_python:
        resume_environment["AGENTSTACK_PYTHON"] = configured_python
    if codex_bin:
        resume_environment["AGENTSTACK_CODEX_BIN"] = codex_bin
    _resume_windows_interop(resume_environment, launch_tools)
    if launch_origin == "child":
        # Apply the verified child settings after the login profile runs, as
        # Claude does. The bootstrap uses the environment to locate its owner.
        exports = "".join(
            f"export {key}={shlex.quote(value)}; " for key, value in resume_environment.items()
        )
        inner = exports + inner
    # Claude in Chrome defaults (possibly in the tmux server env) belong to
    # Claude children; a Codex child must not hand them on to its own spawns.
    inner = 'unset AGENTSTACK_CLAUDE_CHILD_CHROME AGENTSTACK_CLAUDE_CHILD_CHROME_DEVICE; unset AGENTSTACK_AUTO_OPEN_CHILD; ' + inner
    inner = 'unset NO_COLOR; ' + inner
    tmux_environment = [
        argument
        for key, value in resume_environment.items()
        for argument in ("-e", f"{key}={value}")
    ]
    # Confirm a new session was created before optionally opening a window.
    # An attach-on-duplicate launch cannot acknowledge a permission change.
    permission_resume = expected_history_session_id is not None
    start_flags = (["-d", "-P", "-F", "#{session_id}|#{session_created}|#{pid}"]
                   if permission_resume and not permission_husk else ["-A"])
    argv = ["tmux", "new-session", *start_flags, "-s", session, "-c", cwd,
            *tmux_environment, _login_shell(), "-lic", inner]
    if permission_husk or confirmed_husk:
        launch = _launch_claude_resume_tmux(argv, title=session, open_terminal=False, replace_husk=True,
                                            include_identity=permission_resume, expected_husk=permission_husk or confirmed_husk)
    else:
        launch = _launch_resume_tmux(argv, title=session, open_terminal=False if permission_resume else open_terminal)
    if launch.get("ok"):
        tmux_identity = launch.get("tmux_identity", "")
        if permission_resume and not _await_codex_permission_resume(
                session, registration, sid, tmux_identity, **({"require_fresh_receipt": True} if adopting else {})):
            return _unconfirmed_codex_permission_resume(session, registration, tmux_identity)
        detail = f"Codex 会話を tmux で再開 (sid {sid[:8]}… / {cwd})"
        result = {
            "ok": True,
            "action": "resumed",
            "detail": detail,
            "terminal": launch.get("adapter"),
        }
        if permission_resume and _resume_opens_terminal(open_terminal):
            opened = _open_terminal_tmux(["tmux", "attach-session", "-t", tmux_identity.split("|", 1)[0]], title=session)
            if opened.get("ok"):
                result["terminal"] = opened.get("adapter")
            else:
                result["warning"] = "Codex resumed detached; the terminal window could not be opened"
        return result
    return {"ok": False, "error": f"codex resume 起動失敗: {launch.get('error')}"}


def _safe_mtime(p: str) -> float:
    try:
        return os.path.getmtime(p)
    except OSError:
        return 0.0


def _resume_registration(session: str, programs: set[str] | None) -> dict | None:
    """Return the exact project registration, optionally restricted by program."""

    include_profile = programs is not None and bool(
        programs.intersection({"claude", "antigravity", *harness_runtime.HARNESSES}))
    project_key = _project_key()
    if not project_key:
        return None
    if (index := _batched_registrations()) is not None:
        row = index.by_project.get((project_key, session))
        program = (row["program"] or "") if row else ""
        if not row or (programs is not None and program not in programs):
            return None
        claude = include_profile
        return {
            "agent_id": int(row["id"]),
            "agent_name": session,
            "project_key": project_key,
            "program": program,
            "model": (row["model"] or "") if claude else "",
            "task_description": (row["task_description"] or "") if claude else "",
        }
    if not os.path.isfile(DB_PATH):
        return None
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            profile_columns = ", a.model, a.task_description" if include_profile else ""
            row = con.execute(
                f"SELECT a.id, a.program{profile_columns} FROM agents a "
                "JOIN projects p ON a.project_id=p.id "
                "WHERE a.name=? AND p.human_key=? "
                "ORDER BY a.last_active_ts DESC LIMIT 1",
                (session, project_key),
            ).fetchone()
    except sqlite3.Error:
        return None
    program = (row["program"] or "") if row else ""
    if not row or (programs is not None and program not in programs):
        return None
    return {
        "agent_id": int(row["id"]),
        "agent_name": session,
        "project_key": project_key,
        "program": program,
        "model": (row["model"] or "") if "model" in row.keys() else "",
        "task_description": (row["task_description"] or "") if "task_description" in row.keys() else "",
    }


def _dsh_history_binding(session: str, *, session_created=None) -> dict:
    return dsh_history.binding(RUNTIME_DIR, session, _resume_registration(session, {'dsh'}),
                               session_created=session_created)


def _codex_registration(session: str) -> dict | None:
    return _resume_registration(session, {"codex", "codex-cli"})


def _claude_registration(session: str) -> dict | None:
    return _resume_registration(session, {"claude", "claude-code"})


def _claude_history_binding(session: str, *, index=None, session_created=None, conversation_resume=None,
                            stopped=False) -> dict:
    return claude_history.history_binding(
        session, _claude_registration(session), projects=CLAUDE_PROJECTS,
        index=index if index is not None else claude_history.ReceiptIndex(SESSION_INDEX_DIR),
        session_created=session_created, conversation_resume=conversation_resume, stopped=stopped,
    )


@functools.cache
def _codex_rollout_api():
    helper = Path(__file__).with_name("codex_rollout.py")
    return _runtime_runpy.run_path(str(helper))


def _resolve_codex_rollout(session: str, recorded_path: str) -> str | None:
    if not os.path.isabs(recorded_path) or not _valid(session):
        return None
    if recorded_path.endswith(".jsonl") and os.path.isfile(recorded_path):
        return recorded_path
    path = _codex_rollout_api()["resolve_resume_rollout"](recorded_path, RUNTIME_DIR, session)
    return str(path) if path is not None else None


@contextlib.contextmanager
def _codex_receipt_directory(path: Path):
    """Pin the receipt directory, allowing only the standard Darwin root aliases."""
    if os.name != "posix" or not path.is_absolute() or ".." in path.parts:
        raise _PrivateFileError("type", "Codex receipt directory requires a physical absolute path")

    uid = os.getuid()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        parts = path.parts[1:]
        if sys.platform == "darwin" and path.anchor == "/" and parts and parts[0] in {"etc", "tmp", "var"}:
            entry = parts[0]
            info = os.lstat(entry, dir_fd=fd)
            if stat.S_ISLNK(info.st_mode):
                expected = f"private/{entry}"
                if info.st_uid != 0 or os.readlink(entry, dir_fd=fd) not in (expected, f"/{expected}"):
                    raise _PrivateFileError("type", "Codex receipt root alias is unsafe")
                # Walk the known physical path with the same no-follow checks.
                parts = ("private", *parts)
        for part in parts:
            info = os.fstat(fd)
            # Root-owned sticky directories such as the system temp directory
            # protect the entries owned by the dashboard user.
            shared_temp = info.st_uid == 0 and info.st_mode & stat.S_ISVTX
            if info.st_uid not in (0, uid) or (info.st_mode & 0o022 and not shared_temp):
                raise _PrivateFileError("permissions", "Codex receipt directory ancestor is unsafe")
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != uid or info.st_mode & 0o022:
            raise _PrivateFileError("permissions", "Codex receipt directory is unsafe")
        yield fd
    finally:
        os.close(fd)


def _read_codex_receipt(agent_id: int):
    with _codex_receipt_directory(Path(SESSION_INDEX_DIR)) as directory:
        raw = _read_private_regular(
            f"{agent_id}.json", "Codex session receipt", _CODEX_CHILD_STATE_MAX_BYTES,
            dir_fd=directory,
        )
    return json.loads(raw.decode("utf-8"))


def _verified_codex_index(
    session: str,
    registration: dict,
    expected_launch_id: str,
    expected_session_id: str,
    expected_receipt_id: str,
    *,
    cache_files=False,
) -> str | None:
    """Validate one private receipt against registration, launch, and rollout header."""

    agent_id = registration["agent_id"]
    project_key = registration["project_key"]
    try:
        record = _read_codex_receipt(agent_id)
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(record, dict):
        return None

    if record.get("schema_version") != 2:
        return None
    if record.get("binding_kind") != "self" or record.get("provider") != "codex":
        return None
    if record.get("program") != registration["program"]:
        return None
    if type(record.get("agent_id")) is not int or record["agent_id"] != agent_id:
        return None
    if record.get("agent_name") != session or record.get("project_key") != project_key:
        return None
    if record.get("registered_by") != session:
        return None
    if record.get("launch_id") != expected_launch_id:
        return None
    if record.get("receipt_id") != expected_receipt_id:
        return None

    session_id = record.get("session_id")
    transcript_path = record.get("transcript_path")
    if session_id != expected_session_id:
        return None
    if not isinstance(transcript_path, str):
        return None
    transcript_path = _resolve_codex_rollout(session, transcript_path)
    if transcript_path is None:
        return None
    if transcript_path.endswith(".jsonl.zst"):
        rollout = _codex_rollout_api()
        try:
            header_session_id, _cwd = rollout["archive_metadata"](transcript_path)
        except rollout["ArchiveError"] as exc:
            raise _ResumeCapabilityError(exc.code, RESUME_CAPABILITY_MESSAGES[exc.code]) from exc
        if header_session_id != session_id:
            raise _ResumeCapabilityError("id_mismatch", _CODEX_BINDING_REASONS["id_mismatch"])
    else:
        path = os.path.realpath(transcript_path)
        header_session_id, _cwd = _roster_codex_meta(path) if cache_files else _codex_meta(path)
    if header_session_id != session_id:
        return None
    return transcript_path


_CODEX_BINDING_REASONS = {
    "awaiting_hook": "Waiting for this run's history binding receipt.",
    "binding_missing": "This launch has no verified registration binding.",
    "hook_not_observed": (
        "Either the ORRERY Codex plugin is not installed or enabled, or its "
        "lifecycle hooks are not approved. Re-run the ORRERY installer if it "
        "is missing, approve the hooks in Codex /hooks, then start a new "
        "Codex process."
    ),
    "no_transcript": "This run did not provide a usable transcript file.",
    "id_mismatch": "The runtime session ID did not match the rollout metadata.",
    "write_failed": "The verified history receipt could not be written.",
    "unsupported_source": "This runtime lifecycle event could not be bound safely.",
    "receipt_missing": "This run's verified history receipt is unavailable.",
    "invalid_binding": "History binding is unconfirmed because this launch's registration binding is invalid.",
    "disabled": "This session is configured not to save transcript history.",
    "zstd_unavailable": RESUME_CAPABILITY_MESSAGES["zstd_unavailable"],
    "compressed_history_invalid": RESUME_CAPABILITY_MESSAGES["compressed_history_invalid"],
}


def _read_roster_history_json(path, *, cache_files):
    def read():
        try:
            with open(path, encoding="utf-8") as handle:
                return json.load(handle)
        except (OSError, ValueError):
            return None

    if cache_files:
        version = file_version(path, follow_symlinks=True)
        if version is not None and version[2] <= 65536:
            return _ROSTER_HISTORY_FILES.get(("record", path),
                                             lambda: file_version(path, follow_symlinks=True), read)
    return read()


def _codex_history_binding(session: str, *, now: float | None = None, cache_files=False,
                           pane_launch_id: str | None = None) -> dict:
    """Return visible binding state for the current launch, never a guess."""

    registration = _codex_registration(session)
    if registration is None:
        return {
            "history_binding": "unconfirmed",
            "history_binding_reason": _CODEX_BINDING_REASONS["invalid_binding"],
            "history_binding_reason_code": "invalid_binding",
        }
    launch_path = os.path.join(CODEX_LAUNCH_DIR, f"{registration['agent_id']}.json")
    launch = _read_roster_history_json(launch_path, cache_files=cache_files)
    launch_kind = launch.get("launch_kind") if isinstance(launch, dict) else None
    resume_session_id = (
        launch.get("resume_session_id") if isinstance(launch, dict) else None
    )
    fallback_launch_id = (
        launch.get("fallback_launch_id") if isinstance(launch, dict) else None
    )
    fallback_receipt_id = (
        launch.get("fallback_receipt_id") if isinstance(launch, dict) else None
    )
    resume_fields_valid = (
        launch_kind == "startup"
        and resume_session_id is None
        and fallback_launch_id is None
        and fallback_receipt_id is None
    ) or (
        launch_kind == "resume"
        and isinstance(resume_session_id, str)
        and bool(re.fullmatch(r"[0-9A-Fa-f-]{8,}", resume_session_id))
        and isinstance(fallback_launch_id, str)
        and bool(fallback_launch_id)
        and isinstance(fallback_receipt_id, str)
        and bool(fallback_receipt_id)
    )
    valid_common = (
        isinstance(launch, dict)
        and launch.get("schema_version") == 1
        and launch.get("provider") == "codex"
        and launch.get("program") == registration["program"]
        and type(launch.get("agent_id")) is int
        and launch.get("agent_id") == registration["agent_id"]
        and launch.get("agent_name") == session
        and launch.get("project_key") == registration["project_key"]
        and isinstance(launch.get("launch_id"), str)
        and bool(launch.get("launch_id"))
        and (pane_launch_id is None or launch["launch_id"] == pane_launch_id)
        and launch_kind in {"startup", "resume"}
        and resume_fields_valid
        and type(launch.get("binding_conflicted")) is bool
        and (
            launch.get("claimed_session_id") is None
            or (
                isinstance(launch.get("claimed_session_id"), str)
                and bool(launch.get("claimed_session_id"))
            )
        )
        and (
            launch.get("receipt_id") is None
            or (
                isinstance(launch.get("receipt_id"), str)
                and bool(launch.get("receipt_id"))
            )
        )
    )
    if not valid_common:
        reason = "binding_missing" if launch is None else "invalid_binding"
        return {
            "history_binding": "unconfirmed",
            "history_binding_reason": _CODEX_BINDING_REASONS[reason],
            "history_binding_reason_code": reason,
        }
    if launch.get("history_mode") == "disabled" and launch.get("binding_expected") is False:
        return {
            "history_binding": "disabled",
            "history_binding_reason": _CODEX_BINDING_REASONS["disabled"],
            "history_binding_reason_code": "disabled",
        }
    if launch.get("history_mode") != "enabled" or launch.get("binding_expected") is not True:
        return {
            "history_binding": "unconfirmed",
            "history_binding_reason": _CODEX_BINDING_REASONS["invalid_binding"],
            "history_binding_reason_code": "invalid_binding",
        }
    if launch.get("binding_conflicted") is True:
        return {
            "history_binding": "unconfirmed",
            "history_binding_reason": _CODEX_BINDING_REASONS["id_mismatch"],
            "history_binding_reason_code": "id_mismatch",
        }

    claimed_session_id = launch.get("claimed_session_id")
    receipt_id = launch.get("receipt_id")

    # Codex 0.156 emits SessionStart(resume) on the first submitted prompt,
    # not when the REPL opens.  Until that hook claims this fresh expectation,
    # retain only the exact receipt used to choose `codex resume <session_id>`.
    # The nonce pair, registration, requested ID, and rollout header are all
    # revalidated here. Any hook transition sets a current receipt nonce (or a
    # conflict), so this fallback cannot survive a failed/conflicting claim.
    index_target = None
    if isinstance(claimed_session_id, str) and isinstance(receipt_id, str):
        index_target = launch["launch_id"], claimed_session_id, receipt_id
    elif (
        launch_kind == "resume"
        and claimed_session_id is None
        and receipt_id is None
        and launch.get("binding_conflicted") is False
    ):
        index_target = fallback_launch_id, resume_session_id, fallback_receipt_id
    if index_target is not None:
        try:
            transcript = _verified_codex_index(session, registration, *index_target, cache_files=cache_files)
        except _ResumeCapabilityError as exc:
            return {"history_binding": "unconfirmed", "history_binding_reason_code": exc.code,
                    "history_binding_reason": str(exc)}
        if transcript:
            return {
                "history_binding": "bound",
                "history_binding_reason": "",
                "history_binding_reason_code": "bound",
                "history_session_id": index_target[1],
                "transcript_path": transcript,
            }

    reason = launch.get("last_reason")
    if not isinstance(reason, str) or reason not in _CODEX_BINDING_REASONS or reason == "disabled":
        reason = "receipt_missing" if reason == "bound" else "hook_not_observed"
    observed_at = time.time() if now is None else float(now)
    expected_at = launch.get("expected_at")
    grace_age = (
        observed_at - float(expected_at)
        if type(expected_at) in {int, float}
        else None
    )
    if (
        grace_age is not None
        and 0.0 <= grace_age < CODEX_BINDING_GRACE_SECONDS
        and reason == "hook_not_observed"
    ):
        return {
            "history_binding": "pending",
            "history_binding_reason": _CODEX_BINDING_REASONS["awaiting_hook"],
            "history_binding_reason_code": "awaiting_hook",
        }
    return {
        "history_binding": "unconfirmed",
        "history_binding_reason": _CODEX_BINDING_REASONS[reason],
        "history_binding_reason_code": reason,
    }


def _codex_indexed_transcript(session: str) -> str | None:
    """Return a receipt verified for the current Codex launch, or fail closed.

    A Codex rollout has no agent name, so cwd, timestamps and candidate counts
    cannot establish ownership. The session index is authoritative only when
    it agrees with the current project's ORRERY Mail row and with the runtime
    session id in the rollout header. Claude's legacy index reader deliberately
    remains separate because its pre-provider records have a different
    compatibility contract.
    """
    state = _codex_history_binding(session)
    path = state.get("transcript_path")
    return path if state.get("history_binding") == "bound" and isinstance(path, str) else None


def _codex_transcript_path(session: str) -> str | None:
    """Resolve Codex history only through a verified session-index binding.

    This path intentionally has no cache and no timestamp/cwd scan. Reading
    the small index on every request makes a newly written, replaced or removed
    binding visible immediately and prevents a prior guessed path (including a
    cached ``None``) from becoming authority for the current run.
    """
    return _codex_indexed_transcript(session)


def _codex_resume_history_reason(session: str) -> str:
    reason = _codex_history_binding(session)["history_binding_reason_code"]
    return reason if reason in {"zstd_unavailable", "compressed_history_invalid"} else "no_history"


def _codex_archive_events(path: str, session_id: str, limit: int) -> tuple[list[dict], bool]:
    events = deque(maxlen=limit) if limit > 0 else []
    count = 0
    with contextlib.closing(_codex_rollout_api()["archive_lines"](path, session_id)) as lines:
        for line in lines:
            parsed = _codex_line_events(line.decode("utf-8", errors="replace"))
            events.extend(parsed)
            count += len(parsed)
    return list(events), bool(limit > 0 and count > limit)


def _events_from_codex_jsonl(path: str) -> list[dict]:
    """Codex rollout JSONL を Claude 互換の events list に正規化する。

    Codex の構造:
      {"timestamp": ISO, "type": "response_item",
       "payload": {"type":"message", "role":"user|assistant|developer",
                   "content":[{"type":"text", "text":"..."}]}}

    developer ロール（システムプロンプト埋め込み等）はノイズになるので
    除外し、user / assistant のみを events に展開する。
    """
    events: list[dict] = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                events.extend(_codex_line_events(line))
    except OSError:
        pass
    return events


def history_payload(session: str, limit: int) -> dict:
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    # Provider-specific transcript formats must never fall through into
    # another provider's heuristic search. Antigravity stream-json results are
    # not Claude/Codex transcripts, so history is unavailable until a native
    # Antigravity history source is implemented.
    program = _agent_program(session)
    if program.startswith("antigravity"):
        return {
            "ok": False,
            "error": "Antigravity transcript history is not available",
        }
    # codex agent は Claude 用 selfref 探索だと子の transcript を誤マッチする
    # ため、program で先に分岐する（do_resume と同じ理由）。
    binding = {}
    if program.startswith("codex"):
        binding = _codex_history_binding(session)
        path = binding.get("transcript_path")
        if not path:
            if program in {"codex", "codex-cli"}:
                return {"ok": False, "error": binding["history_binding_reason"], **binding}
            return {"ok": False, "error": "Codex transcript history binding is unconfirmed"}
        is_codex = True
    elif program.startswith("claude"):
        path = _transcript_path(session)
        is_codex = False
        if not path:
            binding = _codex_history_binding(session)
            path = binding.get("transcript_path")
            is_codex = bool(path)
    else:
        return {
            "ok": False,
            "error": "Agent provider is unconfirmed; transcript history is unavailable",
        }
    if not path:
        return {
            "ok": False,
            "error": "transcript が見つかりません"
            "（このエージェント名の会話ログがディスク上に存在しない）",
        }
    line_events = _codex_line_events if is_codex else _claude_line_events
    window = {}
    if is_codex and path.endswith(".jsonl.zst"):
        try:
            events, has_more = _codex_archive_events(path, binding["history_session_id"], limit)
        except _codex_rollout_api()["ArchiveError"] as exc:
            reason = _CODEX_BINDING_REASONS[exc.code]
            return {"ok": False, "error": reason, "history_binding": "unconfirmed",
                    "history_binding_reason": reason, "history_binding_reason_code": exc.code}
        total = len(events)
        if limit > 0:
            window = {"history_window": "tail", "has_more": has_more}
        elif limit < 0:
            events = events[-limit:]
    elif limit > 0:
        # Only the newest `limit` events are shown: read them from the end.
        # The total is not counted (that needs the whole file), so `total`
        # equals `shown` and `has_more` says whether older events exist.
        try:
            events, has_more = _tail_events(path, line_events, limit)
        except OSError as e:
            if is_codex:
                events, has_more = [], False
            else:
                return {"ok": False, "error": f"read 失敗: {e}"}
        total = len(events)
        window = {"history_window": "tail", "has_more": has_more}
    else:
        if is_codex:
            events = _events_from_codex_jsonl(path)
        else:
            events = []
            try:
                with open(path, encoding="utf-8") as f:
                    for line in f:
                        events.extend(_claude_line_events(line))
            except OSError as e:
                return {"ok": False, "error": f"read 失敗: {e}"}
        total = len(events)
        if limit and total > limit:
            events = events[-limit:]
    result = {
        "ok": True,
        "session": session,
        "file": os.path.basename(path),
        "source": "codex" if is_codex else "claude",
        "total": total,
        "shown": len(events),
        "events": events,
        **window,
    }
    if is_codex:
        result.update(history_binding="bound", history_binding_reason="")
    return result


# --------------------------------------------------------------------------- #
# Edge messages — network view で edge クリック時の thread side-drawer 用。
#   2 agents (a, b) 間で project_id 一致の messages を双方向に列挙。
#   recipient 側は message_recipients 経由なので 1 message に複数 recipient
#   ある場合は DISTINCT で重複排除しつつ「a と b が含まれる」 message を返す。
# --------------------------------------------------------------------------- #
_EDGE_QUALIFIED_NAME_RE = re.compile(r"[A-Za-z0-9_.\-]+@[A-Za-z0-9_.\-]+")


def _edge_agent_name_valid(name: str) -> bool:
    # Local Mail keeps a remote counterpart as "Name@peer-label". The edge
    # drawer needs those names to read both directions from the local DB, but
    # this relaxation stays local to /api/edge-messages.
    return _valid(name) or (len(name) <= 128 and _EDGE_QUALIFIED_NAME_RE.fullmatch(name) is not None)


def edge_messages_payload(a: str, b: str, limit: int = 60) -> dict:
    if not a or not b:
        return {"ok": False, "error": "a and b required"}
    if not (_edge_agent_name_valid(a) and _edge_agent_name_valid(b)):
        return {"ok": False, "error": "invalid agent name"}
    project_key = _project_key()
    if not project_key:
        return {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            cur.execute(
                """
                SELECT m.id, m.created_ts, m.subject, m.body_md, m.importance,
                       m.thread_id, m.topic, m.ack_required,
                       sa.name AS sender, ra.name AS recipient,
                       mr.kind, mr.read_ts, mr.ack_ts
                FROM messages m
                JOIN projects   p  ON p.id  = m.project_id
                JOIN agents     sa ON sa.id = m.sender_id
                JOIN message_recipients mr ON mr.message_id = m.id
                JOIN agents     ra ON ra.id = mr.agent_id
                WHERE p.human_key = ?
                  AND (
                        (sa.name = ? AND ra.name = ?)
                     OR (sa.name = ? AND ra.name = ?)
                  )
                ORDER BY m.created_ts DESC
                LIMIT ?
                """,
                (project_key, a, b, b, a, max(1, min(200, limit))),
            )
            rows = cur.fetchall()
    except sqlite3.Error as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # 1 message が cc/bcc 等で複数 recipient を持つ場合、上の JOIN で
    # ra.name = ?(a or b) で既に絞られているため、(message_id, recipient)
    # の組は最大2行（双方向の重複は無いはず）。ID で dedup しつつ
    # kind / read_ts / ack_ts は最初に見つかった行のものを採用。
    seen: set = set()
    messages: list = []
    for r in rows:
        if r["id"] in seen:
            continue
        seen.add(r["id"])
        messages.append({
            "id": r["id"],
            "ts": r["created_ts"],
            "ts_unix": _iso_to_epoch(r["created_ts"]),
            "sender": r["sender"],
            "recipient": r["recipient"],
            "subject": r["subject"] or "",
            "body": r["body_md"] or "",
            "importance": (r["importance"] or "").lower(),
            "thread_id": r["thread_id"],
            "topic": r["topic"],
            "ack_required": bool(r["ack_required"]),
            "kind": r["kind"],
            "read_ts": r["read_ts"],
            "ack_ts": r["ack_ts"],
        })
    return {"ok": True, "a": a, "b": b, "count": len(messages),
            "messages": messages}


# --------------------------------------------------------------------------- #
# Topic messages — one topic's messages with every recipient, for add-ons such
#   as a team board that keeps one topic per board (API 80). Read only and local
#   Mail only: it lists bcc recipients, which a peer relay must not, so the path
#   stays out of _PEER_RELAY_ALLOWED_GET_PATHS.
# --------------------------------------------------------------------------- #
_TOPIC_NAME_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")  # the rule Mail applies to a message's topic
_TOPIC_PAGE_DEFAULT = 50
_TOPIC_PAGE_MAX = 200
_TOPIC_QUERY_KEYS = frozenset({"topic", "limit", "before_id", "after_id"})
_SQLITE_INT_MAX = 2**63 - 1
_RECIPIENT_KIND_ORDER = "CASE mr.kind WHEN 'to' THEN 0 WHEN 'cc' THEN 1 WHEN 'bcc' THEN 2 ELSE 3 END"


def topic_messages_payload(topic: str, limit: int = _TOPIC_PAGE_DEFAULT,
                           before_id: int | None = None, after_id: int | None = None) -> dict:
    """One page of a topic's messages, paged by message id.

    Without a cursor, or with ``before_id``, the page is newest first and the
    next older page starts before its last id. With ``after_id`` the page holds
    the messages after that id, oldest first, so a reader that asks again with
    the last id it has skips none beyond ``limit``. Each message carries every
    recipient with its kind and read and ack times; those change on older
    messages too, so a reader re-reads the page it shows. ``reply_to`` is null:
    Mail keeps ``thread_id`` but not a reply's direct parent. The topic matches
    without regard to case, as Mail's own fetch_topic does. A Mail that cannot
    be read answers ``unavailable`` (the route's 503), a bad argument does not.
    In instance scope the same connection checks the Mail instance first; a Mail
    it cannot open or verify raises ``sqlite3.Error``, which the route answers
    with the 503 of the other instance reads.
    """
    if not isinstance(topic, str) or not _TOPIC_NAME_RE.fullmatch(topic):
        return {"ok": False, "error": "topic must be 1-64 letters, digits, hyphens or underscores"}
    if before_id is not None and after_id is not None:
        return {"ok": False, "error": "before_id and after_id do not go together"}
    if any(cursor is not None and not 0 <= cursor <= _SQLITE_INT_MAX for cursor in (before_id, after_id)):
        return {"ok": False, "error": "before_id and after_id are message ids"}
    project_key = _project_key()
    if not project_key:
        return {"ok": False, "unavailable": True, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    limit = max(1, min(_TOPIC_PAGE_MAX, limit))
    oldest_first = after_id is not None
    # lower(topic) is how Mail's fetch_topic matches. With the project id given as a value (not joined by its
    # key), SQLite reads the topic through Mail's (project_id, lower(topic)) index and sorts only its messages.
    where, params = ["lower(m.topic) = lower(?)"], [topic]
    # "+m.id": the id range filters the topic's rows and never steers SQLite to a scan of the whole id range,
    # whatever statistics an ANALYZE left behind.
    if before_id is not None:
        where.append("+m.id < ?")
        params.append(before_id)
    if after_id is not None:
        where.append("+m.id > ?")
        params.append(after_id)
    try:
        con = _db()  # in instance scope, it also checks that this is the configured Mail instance
    except sqlite3.Error as e:
        if _INSTANCE_SCOPE is not None:
            raise  # not opened, or another instance: the route answers it like the other instance reads
        return {"ok": False, "unavailable": True, "error": f"{type(e).__name__}: {e}"}
    try:
        with con:
            con.row_factory = sqlite3.Row
            project = con.execute("SELECT id FROM projects WHERE human_key = ?", (project_key,)).fetchone()
            rows = [] if project is None else con.execute(
                f"""
                SELECT m.id, m.created_ts, m.subject, m.body_md, m.importance,
                       m.thread_id, m.ack_required, sa.name AS sender
                FROM messages m
                JOIN agents sa ON sa.id = m.sender_id
                WHERE m.project_id = ? AND {" AND ".join(where)}
                ORDER BY m.id {"ASC" if oldest_first else "DESC"}
                LIMIT ?
                """,
                (project["id"], *params, limit + 1),
            ).fetchall()  # no such project: an empty page, without asking
            has_more, rows = len(rows) > limit, rows[:limit]
            recipients: dict[int, list] = {row["id"]: [] for row in rows}
            if rows:
                marks = ",".join("?" * len(rows))
                for r in con.execute(
                    f"""
                    SELECT mr.message_id, ra.name, mr.kind, mr.read_ts, mr.ack_ts
                    FROM message_recipients mr
                    JOIN agents ra ON ra.id = mr.agent_id
                    WHERE mr.message_id IN ({marks})
                    ORDER BY mr.message_id, {_RECIPIENT_KIND_ORDER}, ra.name
                    """,
                    list(recipients),
                ):
                    recipients[r["message_id"]].append(
                        {"name": r["name"], "kind": r["kind"], "read_ts": r["read_ts"], "ack_ts": r["ack_ts"]})
    except sqlite3.Error as e:  # a locked or unreadable Mail: the server's problem, not the query's
        return {"ok": False, "unavailable": True, "error": f"{type(e).__name__}: {e}"}
    messages = [{
        "id": row["id"],
        "ts": row["created_ts"],
        "ts_unix": _iso_to_epoch(row["created_ts"]),
        "sender": row["sender"],
        "subject": row["subject"] or "",
        "body_md": row["body_md"] or "",
        "importance": (row["importance"] or "").lower(),
        "ack_required": bool(row["ack_required"]),
        "thread_id": row["thread_id"],
        "reply_to": None,
        "recipients": recipients[row["id"]],
    } for row in rows]
    page = {"ok": True, "topic": topic, "order": "oldest_first" if oldest_first else "newest_first",
            "count": len(messages), "has_more": has_more, "messages": messages}
    if messages:
        page["next_after_id" if oldest_first else "next_before_id"] = messages[-1]["id"]
    return page


# --------------------------------------------------------------------------- #
# messages-since — network view の comet アニメ用に since 以降の新規 message
#   を取得。複数 recipient は 1 行ずつ展開して返す（comet を分けて飛ばす）。
#   リプレイ防止のため since は now-300s 未満には遡らない。
# --------------------------------------------------------------------------- #
_BODY_HEAD_STRIP_RE = re.compile(r"^[#>*\-\s`]+")

def messages_since_payload(since_ts: int, limit: int = 80) -> dict:
    now = int(time.time())
    since_ts = max(int(since_ts or 0), now - 300)
    project_key = _project_key()
    if not project_key:
        return {"ok": True, "now": now, "since": since_ts, "messages": []}
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            # created_ts は ISO 文字列 (例 "2026-05-21 01:35:26.258733")
            # で保存されているため、unix int の since と直接比較できない。
            # strftime('%s', ...) で int 化して比較する。
            # DESC + reverse で「最新 N 件」を確実に拾う（バースト時の取りこぼし防止）
            cur.execute(
                """
                SELECT m.id,
                       CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts_unix,
                       m.subject, m.body_md, m.importance,
                       m.thread_id, sa.name AS sender, ra.name AS recipient,
                       mr.kind
                FROM messages m
                JOIN projects p ON p.id = m.project_id
                JOIN agents sa ON sa.id = m.sender_id
                JOIN message_recipients mr ON mr.message_id = m.id
                JOIN agents ra ON ra.id = mr.agent_id
                WHERE p.human_key = ?
                  AND CAST(strftime('%s', m.created_ts) AS INTEGER) > ?
                ORDER BY m.created_ts DESC, m.id DESC
                LIMIT ?
                """,
                (project_key, since_ts, max(1, min(200, limit))),
            )
            rows = list(reversed(cur.fetchall()))
    except sqlite3.Error as e:
        return {"ok": False, "now": now, "error": f"{type(e).__name__}: {e}",
                "messages": []}
    out: list = []
    for r in rows:
        body = (r["body_md"] or "").strip()
        # 本文先頭の見出し/箇条書きマーカーを軽く除去して読める形に
        first = body.split("\n", 1)[0] if body else ""
        excerpt = _BODY_HEAD_STRIP_RE.sub("", first)[:120]
        out.append({
            "id": r["id"],
            "ts": r["ts_unix"],
            "sender": r["sender"],
            "recipient": r["recipient"],
            "subject": (r["subject"] or "").strip()[:90],
            "excerpt": excerpt,
            "importance": (r["importance"] or "normal").lower(),
            "kind": r["kind"],
            "thread_id": r["thread_id"],
        })
    return {"ok": True, "now": now, "since": since_ts, "messages": out}


# --------------------------------------------------------------------------- #
# Agent history (Task E) — detail panel の 24h sparkline 用。
#   ORRERY Mail SQLite から 1 エージェントの「送信 / 受信 / spawn / retire」を
#   時系列順に返す。live state ではなく past trace を可視化するための専用源。
#
# 区分判定:
#   - mail_sent / mail_recv : message_recipients の sender/recipient 関係
#   - spawn      : subject が 「タスク依頼」or 「Task X:」 で始まる送信 → 子起動
#   - retire     : agents.retired_at がウィンドウ内に入っている場合
#   - context_warn は本セッションでは未実装（live で別系統に出すべきため）
#
# 60s in-memory cache（同じ name+hours へのバースト fetch を吸収）。
# 出力イベント数は 200 件上限（超えたら時間で均等間引き＝spike を保つ）。
# --------------------------------------------------------------------------- #
_HIST_CACHE: dict[tuple[str, int], tuple[float, dict]] = {}
_HIST_TTL = 60.0
_HIST_LOCK = threading.Lock()
_SPAWN_SUBJ_RE = re.compile(
    r"^(?:\s*re:\s*)?(?:タスク依頼|Task\s+[A-Z0-9][\w\-]*\s*[:：])",
    re.IGNORECASE,
)


def _classify_sent_subject(subj: str) -> str:
    if subj and _SPAWN_SUBJ_RE.match(subj):
        return "spawn"
    return "mail_sent"


# Task H: transcript JSONL から `?` (permission prompt 待ち) を抽出。
#   ヒューリスティクス: tool_use → 対応 tool_result の gap が ASK_GAP_MIN_S 以上
#   ある場合、その間を ask 状態とみなす（ユーザー承認待ち）。完璧ではないが
#   実用上「Edit/Write/Bash で人間が物理キーを叩く間」を概ね捉える。
#   ・toolUse 検出対象: 権限ダイアログが頻出する Tool 一式
#   ・per-agent cap: 16 イベント (start/end ペア×8) で UI を埋め尽くさない
_ASK_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit", "Bash"}
_ASK_GAP_MIN_S = 25       # gap [s] 以上で ask 状態とみなす
_ASK_CAP_PER_AGENT = 16   # events 数の上限（pair なので÷2）
_ASK_CACHE: dict[tuple[str, int, int], tuple[float, list[dict]]] = {}
_ASK_CACHE_TTL = 120.0    # 2 分: transcript 走査は重いので長めキャッシュ
_ASK_CACHE_LOCK = threading.Lock()


def _extract_ask_events(path: str | None, name: str,
                        since: int, until: int) -> list[dict]:
    """transcript JSONL → ask_start / ask_end events list。

    cache key = (transcript path, since, until) で 2 分 TTL。
    path=None / 読めない / 該当 0 件 → 空 list を返す（replay は壊れない）。
    """
    if not path or since <= 0 or until <= since:
        return []
    key = (path, since, until)
    now = time.time()
    with _ASK_CACHE_LOCK:
        hit = _ASK_CACHE.get(key)
        if hit and (now - hit[0]) < _ASK_CACHE_TTL:
            return hit[1]
    events: list[dict] = []
    pending: dict[str, int] = {}   # tool_use_id -> ts
    try:
        with open(path, "rb", buffering=1 << 20) as f:
            for line in f:
                # A literal block type needs an underscore. Every escaped
                # character in either ASCII block type starts with \u00.
                if not ((b"_" in line and (b'"tool_use"' in line or (pending and b'"tool_result"' in line)))
                        or (b"\\" in line and b"\\u00" in line)):
                    continue
                try:
                    o = json.loads(line.decode("utf-8", errors="ignore"))
                except ValueError:
                    continue
                ts = _iso_to_epoch(o.get("timestamp", ""))
                if not ts:
                    continue
                # 範囲外は読み飛ばし (transcript は時系列なので break しても良いが
                #  並びが乱れているケースを許容して continue にしている)
                if ts < since:
                    continue
                if ts > until + 300:
                    # 末尾の十分先まで来たら打ち切り (transcript は append-only)
                    break
                msg = o.get("message") or {}
                content = msg.get("content")
                if not isinstance(content, list):
                    continue
                for blk in content:
                    if not isinstance(blk, dict):
                        continue
                    bt = blk.get("type")
                    if bt == "tool_use":
                        tname = blk.get("name", "")
                        if tname in _ASK_TOOLS:
                            tid = blk.get("id")
                            if isinstance(tid, str):
                                pending[tid] = ts
                    elif bt == "tool_result":
                        tid = blk.get("tool_use_id")
                        if not isinstance(tid, str):
                            continue
                        start_ts = pending.pop(tid, 0)
                        if not start_ts:
                            continue
                        gap = ts - start_ts
                        if gap < _ASK_GAP_MIN_S:
                            continue
                        if start_ts < since or start_ts > until:
                            continue
                        events.append({
                            "ts": start_ts, "kind": "ask_start",
                            "agent": name, "ref": "", "subject": "",
                            "importance": "normal",
                            "sender": name, "recipient": "",
                            "id": None,
                        })
                        events.append({
                            "ts": min(ts, until), "kind": "ask_end",
                            "agent": name, "ref": "", "subject": "",
                            "importance": "normal",
                            "sender": name, "recipient": "",
                            "id": None,
                        })
                        if len(events) >= _ASK_CAP_PER_AGENT:
                            break
                if len(events) >= _ASK_CAP_PER_AGENT:
                    break
    except OSError:
        events = []
    with _ASK_CACHE_LOCK:
        _ASK_CACHE[key] = (now, events)
        if len(_ASK_CACHE) > 64:
            for k, _ in sorted(_ASK_CACHE.items(), key=lambda kv: kv[1][0])[:16]:
                _ASK_CACHE.pop(k, None)
    return events


def agent_history_payload(name: str = "", hours: int | None = 24,
                          names: list[str] | None = None,
                          include_pane_states: bool = False) -> dict:
    """Single (`name`) or multi-agent (`names`) history payload.

    Task G: `names=` is the union/replay path. Events get an `agent` field
    (whose timeline this row belongs to). Mail events seen by both endpoints
    in the selected set are de-duplicated to the sender-side row so the
    mail-comet engine doesn't fire two comets for one message.

    Task G+ (auto-range): `hours=None` means "fit window to actual event
    range" — we fetch a generous 7d window, then crop to [oldest, newest]
    with ±5% pad. Empty range falls back to 1h. Caller can still pin the
    window explicitly with `hours=N` (existing behavior).
    """
    if names:
        unique = [n for n in dict.fromkeys(names) if _valid(n)]
        if not unique:
            return {"ok": False, "error": "invalid agent names"}
        names_list = unique
        is_multi = len(names_list) > 1
    else:
        if not _valid(name):
            return {"ok": False, "error": "invalid agent name"}
        names_list = [name]
        is_multi = False
    # hours_in: 明示 hours は keep、None は auto-range path へ
    auto_range = hours is None
    if not auto_range:
        hours = max(1, min(168, int(hours)))  # 1h .. 7d
    fetch_hours = 168 if auto_range else hours        # auto は 7d ぶん引いて crop
    cache_key: tuple = (tuple(sorted(names_list)), hours, bool(include_pane_states))
    now = int(time.time())
    # キャッシュヒット（now はキャッシュ時刻のまま）
    with _HIST_LOCK:
        ent = _HIST_CACHE.get(cache_key)
        if ent and (time.time() - ent[0]) < _HIST_TTL:
            return ent[1]

    project_key = _project_key()
    if not project_key:
        return {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    since = now - fetch_hours * 3600
    agent_infos: dict[str, dict] = {}   # name -> {id, inception_ts, retired_at}
    raw_events: list[dict] = []
    selected_names: set[str] = set(names_list)
    try:
        with _db() as con:
            con.row_factory = sqlite3.Row
            cur = con.cursor()
            for nm in names_list:
                cur.execute(
                    f"""
                    SELECT a.id, a.program, a.inception_ts, {_retired_at_select()}
                    FROM agents a
                    JOIN projects p ON p.id = a.project_id
                    WHERE p.human_key = ? AND a.name = ?
                      AND COALESCE(a.program, '') != 'peer-mail'
                    ORDER BY a.last_active_ts DESC
                    LIMIT 1
                    """,
                    (project_key, nm),
                )
                row = cur.fetchone()
                if not row:
                    continue
                agent_infos[nm] = {
                    "id": row["id"],
                    "program": row["program"],
                    "inception_ts": row["inception_ts"],
                    "retired_at": row["retired_at"],
                }
            if not agent_infos:
                return {"ok": False, "error": "agent not found"}

            for nm, info in agent_infos.items():
                agent_id = info["id"]
                # Expand one event per recipient so replay can animate every
                # broadcast edge.  The client groups cards sharing a message
                # id, while ``rcpt_n`` preserves the recipient count label.
                cur.execute(
                    """
                    SELECT m.id,
                           CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts,
                           m.subject, m.importance, m.thread_id,
                           ra.name AS recipient,
                           (SELECT COUNT(DISTINCT mr2.agent_id)
                              FROM message_recipients mr2
                              WHERE mr2.message_id = m.id) AS rcpt_n
                    FROM messages m
                    JOIN projects p ON p.id = m.project_id
                    JOIN message_recipients mr ON mr.message_id = m.id
                    JOIN agents ra ON ra.id = mr.agent_id
                    WHERE p.human_key = ?
                      AND m.sender_id = ?
                      AND CAST(strftime('%s', m.created_ts) AS INTEGER) >= ?
                    GROUP BY m.id, ra.id
                    ORDER BY m.created_ts ASC, ra.id ASC
                    """,
                    (project_key, agent_id, since),
                )
                for r in cur.fetchall():
                    subj = (r["subject"] or "").strip()
                    kind = _classify_sent_subject(subj)
                    raw_events.append({
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": kind,
                        "ref": r["recipient"] or "",
                        "subject": subj[:140],
                        "importance": (r["importance"] or "normal").lower(),
                        "agent": nm,
                        "sender": nm,
                        "recipient": r["recipient"] or "",
                        "rcpt_n": r["rcpt_n"] or 1,
                        "thread_id": r["thread_id"],
                    })
                # 受信
                cur.execute(
                    """
                    SELECT m.id,
                           CAST(strftime('%s', m.created_ts) AS INTEGER) AS ts,
                           m.subject, m.importance, m.thread_id,
                           sa.name AS sender
                    FROM messages m
                    JOIN projects p ON p.id = m.project_id
                    JOIN message_recipients mr ON mr.message_id = m.id
                    JOIN agents sa ON sa.id = m.sender_id
                    WHERE p.human_key = ?
                      AND mr.agent_id = ?
                      AND CAST(strftime('%s', m.created_ts) AS INTEGER) >= ?
                    ORDER BY m.created_ts ASC
                    """,
                    (project_key, agent_id, since),
                )
                for r in cur.fetchall():
                    raw_events.append({
                        "id": r["id"],
                        "ts": r["ts"],
                        "kind": "mail_recv",
                        "ref": r["sender"] or "",
                        "subject": (r["subject"] or "").strip()[:140],
                        "importance": (r["importance"] or "normal").lower(),
                        "agent": nm,
                        "sender": r["sender"] or "",
                        "recipient": nm,
                        "thread_id": r["thread_id"],
                    })
                # retire
                retire_ts = _iso_to_epoch(info["retired_at"]) if info["retired_at"] else 0
                if retire_ts and retire_ts >= since:
                    raw_events.append({
                        "id": None,
                        "ts": retire_ts,
                        "kind": "retire",
                        "ref": "",
                        "subject": "agent retired",
                        "importance": "normal",
                        "agent": nm,
                        "sender": nm,
                        "recipient": "",
                    })
    except sqlite3.Error as e:
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}

    # Dedupe — when sender も recipient も選択集合に居る mail は sender 側のみ採用
    sent_msg_ids = {
        e["id"] for e in raw_events
        if e["kind"] in ("mail_sent", "spawn") and e["id"] is not None
    }
    deduped: list[dict] = []
    for e in raw_events:
        if (
            e["kind"] == "mail_recv"
            and e["id"] in sent_msg_ids
            and e.get("sender") in selected_names
        ):
            continue
        deduped.append(e)
    events = deduped

    # Task H: transcript から ask_start/ask_end を mining (include_pane_states 時)
    # transcript が無い / Codex / Edit 系を呼ばない agent は何も追加されない。
    if include_pane_states:
        ask_window_until = max((e["ts"] for e in events), default=now) if events else now
        for nm, info in agent_infos.items():
            # Only Claude has these tool wait markers. Keep legacy lookups for unknown programs.
            if agent_card.HARNESS_KIND.get(info["program"]) not in (None, "claude"):
                continue
            tpath = _transcript_path(nm)
            if not tpath:
                continue
            ask_evs = _extract_ask_events(tpath, nm, since, ask_window_until)
            events.extend(ask_evs)

    events.sort(key=lambda ev: ev["ts"])

    # ── auto-range: hours 省略時は events の min/max を ±5% pad して window 化 ──
    # 明示 hours の場合は range = [since, now] をそのまま採用（互換性のため now_ts も維持）。
    if auto_range:
        if events:
            ev_min = events[0]["ts"]
            ev_max = events[-1]["ts"]
            span = max(1, ev_max - ev_min)
            pad = int(span * 0.05)
            range_start = max(since, ev_min - pad)
            # newest event より先には伸ばさない（"now" は range の右端＝最終イベント時刻）
            range_end = min(now, ev_max + pad)
            # ただし span が極端に短い (5min 未満) と scrubber が tap しづらいので 5min まで膨らます
            if (range_end - range_start) < 300:
                cx = (range_end + range_start) // 2
                range_start = max(since, cx - 150)
                range_end = min(now, cx + 150)
        else:
            # 0 件: fallback 1h を「直近 1h」として返す（events も range も虚無）
            range_end = now
            range_start = now - 3600
    else:
        range_start = since
        range_end = now

    # 上限間引き（spawn/retire/exit/ask は温存 — topology & 状態変化は希少だから）
    #   さらに multi 選択時は「選択エージェント同士の mail」も温存する。これが
    #   replay の主役（=ユーザーが見たい会話）であり、stride 間引きに巻き込むと
    #   "6 件やりとりしたのに 1 件しか出ない" になる（third-party との cross-
    #   traffic で total_raw が膨らみ、pair の大半が stride から外れて消える）。
    #   GROUP-ONLY フィルタはこの events をさらに絞るだけなので、ここで pair を
    #   落とすとフロント側ではもう回復できない。pair は全件残し、間引くのは
    #   third-party を含む周辺トラフィックのみ。
    def _is_in_group_mail(e: dict) -> bool:
        if e.get("kind") not in ("mail_sent", "mail_recv"):
            return False
        s = e.get("sender")
        # recipient は multi 宛で "Name +N" 形になりうるので先頭名で判定
        r = (e.get("recipient") or "").split(" ", 1)[0]
        return s in selected_names and r in selected_names

    max_events = 400 if is_multi else 200
    total_raw = len(events)
    if total_raw > max_events:
        keep_kinds = {"spawn", "retire", "exit", "ask_start", "ask_end"}
        keep_idx = {
            i for i, e in enumerate(events)
            if e["kind"] in keep_kinds or (is_multi and _is_in_group_mail(e))
        }
        keep_idx.add(0)
        keep_idx.add(total_raw - 1)
        budget = max_events - len(keep_idx)
        if budget > 0:
            stride = max(1, total_raw // budget)
            for i in range(0, total_raw, stride):
                keep_idx.add(i)
                if len(keep_idx) >= max_events:
                    break
        events = [events[i] for i in sorted(keep_idx)]

    # Task H: range_start 時点での graph state snapshot
    #   alive_agents = inception_ts ≤ range_start AND (retired_at は range_start より後 / 未 retire)
    #   時刻が分からない agent は alive 扱い（保守的 fallback）。
    alive_agents: list[str] = []
    for nm, info in agent_infos.items():
        inc = _iso_to_epoch(info["inception_ts"])
        ret = _iso_to_epoch(info["retired_at"]) if info["retired_at"] else 0
        if (not inc) or inc <= range_start:
            if (not ret) or ret > range_start:
                alive_agents.append(nm)
    # auto モードでは since_ts / now_ts を「窓の見える側」に合わせる（UI が
    # この値で sparkline / scrubber を組むため）。total_raw は dedupe 後の本数。
    payload: dict = {
        "ok": True,
        "hours": hours,            # 明示時は秒数、auto 時は None
        "auto_range": auto_range,
        "since_ts": range_start,
        "now_ts": range_end,
        "range": {"start_ts": range_start, "end_ts": range_end},
        "total_raw": total_raw,
        "events": events,
        "initial_state": {
            "ts": range_start,
            "alive_agents": alive_agents,
        },
        "include_pane_states": bool(include_pane_states),
    }
    if is_multi:
        payload["names"] = list(agent_infos.keys())
        payload["agents"] = {
            nm: {
                "inception_ts": _iso_to_epoch(info["inception_ts"]),
                "retired_ts": _iso_to_epoch(info["retired_at"]) or None,
            }
            for nm, info in agent_infos.items()
        }
    else:
        only = next(iter(agent_infos))
        info = agent_infos[only]
        payload["name"] = only
        payload["inception_ts"] = _iso_to_epoch(info["inception_ts"])
        payload["retired_ts"] = (
            _iso_to_epoch(info["retired_at"]) if info["retired_at"] else None
        )
    with _HIST_LOCK:
        _HIST_CACHE[cache_key] = (time.time(), payload)
        # 簡易 LRU 風: 50 entries 超えたら古い順に間引き
        if len(_HIST_CACHE) > 50:
            for k, _ in sorted(_HIST_CACHE.items(), key=lambda kv: kv[1][0])[:10]:
                _HIST_CACHE.pop(k, None)
    return payload


try:
    from dashboard.terminal_state import (
        _ASK_CODEX_RE, _ASK_Q_RE, _CTX_CODEX_LEFT_RE,
        _CTX_CODEX_USED_RE, _CTX_RE, _QUESTION_RE, _WORK_CLAUDE_TASK_RE, _WORK_CODEX_RE,
        _WORK_RE, _CODEX_WEEKLY_CONTINUATION_RE, CODEX_PROMPT_ROWS, _codex_empty_prompt,
        CODEX_STATUS_MODEL_RE as _CODEX_MODEL_FOOTER_RE, codex_composer_footer, codex_composer_frame_width,
        codex_inline_weekly_valid, codex_model_effort, compact_readiness, compact_refusal,
        current_modal_activity, normalize as normalize_terminal, pane_fenced_rows as _pane_fenced_rows, reader_compaction,
    )
except ModuleNotFoundError:
    from terminal_state import (
        _ASK_CODEX_RE, _ASK_Q_RE, _CTX_CODEX_LEFT_RE,
        _CTX_CODEX_USED_RE, _CTX_RE, _QUESTION_RE, _WORK_CLAUDE_TASK_RE, _WORK_CODEX_RE,
        _WORK_RE, _CODEX_WEEKLY_CONTINUATION_RE, CODEX_PROMPT_ROWS, _codex_empty_prompt,
        CODEX_STATUS_MODEL_RE as _CODEX_MODEL_FOOTER_RE, codex_composer_footer, codex_composer_frame_width,
        codex_inline_weekly_valid, codex_model_effort, compact_readiness, compact_refusal,
        current_modal_activity, normalize as normalize_terminal, pane_fenced_rows as _pane_fenced_rows, reader_compaction,
    )
# --------------------------------------------------------------------------- #
# Agent runtime probe — コンテキスト残量(HP) + 動作状態を tmux ペインから読む
#   Claude Code / Codex の TUI 表示を read-only パース。新データ源は持たない。
#   - ctx_used : Claude "ctx: N% used" / Codex "Context N% left|used" → HP
#   - act_state: work(生成中) / wait(返答待ち) / ask(承認待ち)
#   capture-pane は重いので running セッションのみ・4.5s TTL でキャッシュ
#   （フロントの /api/graph ポーリング=5s と同位相にして 1 周期 1 capture）。
#   ※ Claude と Codex は書式が排他（"ctx: N% used" は Claude のみ、"Context
#     N% left" は Codex のみ）なので両方 try しても誤マッチしない。各 Codex
#     書式は実ペインで確証済み（cxprobe 観測 2026-06-02）。
# --------------------------------------------------------------------------- #
# Codex ステータスライン: "gpt-5.5 medium · Context 70% left · ~/path"。
#   "left"=残量(→used=100-N) / "used"=使用率。Claude の _CTX_RE と排他。
# 生成中: 入力ロック中ヒント or 経過時間+トークンカウンタの作業ステータス行
#   実測例: "✽ Stewing… (2m 46s · ↓ 8.5k tokens · thought for 1s)"
# Claude Code 新TUI (2026-08 実測): タスクwidget 稼働時のスピナー行は
#   "✽ <進行中タスク名>…" だけになり、esc to interrupt・経過時間・token 数が
#   一切出ない → _WORK_RE 全滅で work が wait に化ける。グリフ行＋折返し2行以内の
#   "…" を作業中の証拠にする。タスク名折返しでグリフが単独行になる形も許容。
#   idle ペインにグリフ開始行が残らないことを Claude 6 ペインで負例確認済み。
#   "·" は単独行だと汎用的すぎるので "…" 必須側のみに含める。
#   ⚠ 2026-08-03 修正: 初版は待機中を work と誤判定した。同じグリフが **完了
#   マーカー** ("✻ Cooked for 8s") にも使われ、しかも継続行が空行を跨いで別
#   ブロックまで届いたため、無関係な過去ログの "…" と結合していた。2点で塞ぐ:
#     (1) 継続行は非空行のみ = 空行は折返しでなく別ブロックの開始
#     (2) グリフ行が "… for 8s" 形の完了マーカーなら除外（末尾が "…" の正当な
#         スピナーは末尾が duration でないので巻き添えにならない）
#   全 tmux 37 セッションで現行版と比較し、落ちるのは誤検知1体のみ・正しい
#   work 判定は不変であることを実測済み。
# Codex 生成中スピナー行: "• Working (1s • esc to interrupt)" / "• Thinking (…"。
#   "esc to interrupt" は _WORK_RE でも拾えるが、文言変更に備え spinner+経過尺
#   (… (Ns) という形)も正本にする。prose 誤マッチを避けるため経過尺を必須化。
# 承認待ち: 権限プロンプト "Do you want to …?" + 番号付き選択(❯ 1. …)。
#   旧 y/n 系もフォールバック。※実プロンプトで書式確定させること。
# Codex 承認待ちモーダルの確定フッター。番号付き選択のセレクタが › (U+203A)
#   で Claude と別字形なので、常時出るこのフッター行を正本にする。
#   実ペイン: "Press enter to confirm or esc to cancel"。
# AskUserQuestion ウィジェット: フッターに "Enter to select" + "Esc to cancel" が
# 同じ 1 行に並ぶ（中黒 · や Tab/Arrow keys を挟む）。DOTALL にすると過去スク
# ロールに残った報告本文等にも誤マッチするため敢えて単一行にする。
# 2026-05-20 FrostyEinstein が完了報告本文に regex 文字列を書いた瞬間、自分自身が
# question 判定される自己マッチ事故が発生。
# コンテキスト窓: ステータスラインの "Opus 4.7 (1M context)" を直読み。
#   登録モデル文字列より確実（実セッションが報告する値そのもの）。
_WIN_RE = re.compile(r"\(\s*([\d.]+\s*[MK])\s*context\s*\)", re.IGNORECASE)
_WIN_MODEL_RE = re.compile(
    r"(?im)^\s*Model:\s*[^\n]*\bwith\s+([\d.]+\s*[MK])\s+context\b"
)
# 狭いペインでは Claude の Model 行が ``with 1M con…`` の途中で省略
# される。この緩和は Model: 行の末尾だけに限定し、通常の会話やコードに
# 出てくる ``1M con`` を context window と誤読しない。
_WIN_TRUNC_RE = re.compile(
    r"(?im)^\s*Model:\s*[^\n]*\bwith\s+([\d.]+\s*[MK])\s+"
    r"con(?:t(?:e(?:x(?:t)?)?)?)?(?:[.…]{1,3})?\)?\s*$"
)
_CODEX_USAGE_WINDOW = r"(?:5h|daily|weekly|monthly|annual|(?:secondary )?usage)"
_CODEX_USAGE_PERCENT = r"(?:100|[1-9]?\d|<1)%"
# Codex falls back to a shorter notice when the composer has less space.
_CODEX_USAGE_WARNING_RE = re.compile(
    rf" *⚠ {_CODEX_USAGE_WINDOW}(?:"
    rf" limit: (?:only )?{_CODEX_USAGE_PERCENT} left"
    r"(?: · resets at (?:(?:[01]\d|2[0-3]):[0-5]\d|(?:[1-9]|1[0-2]):[0-5]\d [AP]M)"
    r"(?: on (?:[1-9]|[12]\d|3[01]) (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))?)?"
    r"(?: · /status)?"
    rf"| {_CODEX_USAGE_PERCENT} left)")
_NUMBERED_OPTION_RE = re.compile(r"\d+[.)](?:\s|$)")
_STATUSLINE_HINT_RE = re.compile(
    r"ctx:\s*\d+%\s*used|Context\s+\d+%\s*(?:left|used)"
    # Codex footer before any context is used: "gpt-5.6-terra medium · ~/dir"
    r"|" + _CODEX_MODEL_FOOTER_RE.pattern +
    # Claude's /model or /status line: "Model: Default (Opus 5 with 1M context)"
    r"|^\s*Model:\s",
    re.IGNORECASE)
# 狭いペインでは Claude の statusline が "ctx: 36% u…" で切れる。"used" まで
# 読めないので ctx_used には使わないが、入力欄の chrome であることは変わり
# ない。これを見落とすと composer 自体が確定せず、直上のスピナーが current
# block の末尾に来ないため work が wait に化ける。
_CLIPPED_CTX_STATUS_RE = re.compile(
    r"ctx:\s*\d+%\s*(?:u(?:s(?:e(?:d)?)?)?\s*)?[.…]{1,3}\s*$",
    re.IGNORECASE)


_MODEL_RULE = re.compile(r"[─━]{8,}(?: +[^─━\s][^\n]*? +[─━]+)?")
_CLAUDE_MODEL_FIELD = re.compile(
    r"(?:Claude )?(Opus|Sonnet|Haiku|Fable|Mythos) (\d+(?:\.\d+)?)"
    r"(?: \([\d.]+\s*[MK] context\))?", re.IGNORECASE)
_CLAUDE_MODEL_MODE = re.compile(r"(?:⏵⏵ (?:auto mode|accept edits) on|⏸ manual mode on)(?:\s.*)?")
_AGY_MODEL_EFFORT = r"low|medium|high|xhigh|max"
_AGY_MODEL_ID = r"gemini[- ]\d+(?:\.\d+)?(?:[- ][a-z][a-z0-9]{0,30}){0,4}"
_AGY_MODEL_FOOTER = re.compile(
    r"(?:(?:\? for shortcuts|esc to (?:cancel|interrupt))\s{2,})?"
    r"(?:(?P<mode>auto|plan|accept[- ]edits)\s+·\s+)?"
    rf"(?P<model>{_AGY_MODEL_ID})(?: \((?P<label_effort>{_AGY_MODEL_EFFORT})\))?"
    rf"(?:\s+·\s+(?P<effort>{_AGY_MODEL_EFFORT}))?", re.IGNORECASE)
_AGY_CONTROL_HINTS = {"? for shortcuts", "esc to cancel", "esc to interrupt"}
_AGY_MENU_CONTINUATION_RE = re.compile(
    r"(?:[2-9]|[1-9]\d+)[.)](?:\s.*)?|esc to cancel|enter to (?:select|confirm|submit)"
    r"|↑/↓ Navigate(?: · (?:tab Amend(?: · ctrl\+g edit/expand command)?"
    r"|enter Select(?: · (?:tab Complete|esc Skip))?|space Toggle · enter Submit · esc Skip))?",
    re.IGNORECASE)
_AGY_RULE = re.compile(r"[─━]{8,}")
_AGY_PROMPT = re.compile(r">(?:[ \t]+(.*))?")
_AGY_TIMER = re.compile(
    r" *● \[(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\] (?:\d+[hms](?: \d+[ms]){0,2}) timer running")
# agy draws two spaces after the spinner glyph and names the current step: a
# fixed label, the running tool, or the model's thought title cut at the pane
# width. After the first second it appends the elapsed time. The cockpit bridge
# reads the same row with AGY_SPINNER.
_AGY_WORK = re.compile(
    r"[⠁-⣿]\s+\S.*(?:\.{3}|…)(?: (?:\d+h )?(?:\d+m )?\d+s)?")
# During a turn with pending artifacts agy shows this row under the spinner.
_AGY_TIP = re.compile(r"└ Tip: \S.*")
_CLAUDE_WARNING_START = re.compile(r"( {2,})⚠️?[ \t]+(\S.*)")
_CLAUDE_CHILD_TASK = re.compile(
    r"  ◯ \S.* (?:\d+h )?(?:\d+m )?\d+s(?: · [↑↓] [\d.,]+[kKmM]? tokens)?")
_CLAUDE_WRAPPED_PROGRESS = re.compile(
    r"\((?:running [^()·]{1,80} · )?(?:(\d+)h )?(?:(\d+)m )?(\d+)s"
    r"(?: · (?:[↑↓] [\d.,]+[kKmM]? tokens|thinking|thought for \d+s))*\)")
_CLAUDE_UPDATE_NOTICE = re.compile(
    r" *✔ Update installed · (?:/restart to apply|Restart to update|Restart to u…)")
_HARNESS_MODEL_PROVIDER = {"claude": "anthropic", "codex": "openai", "antigravity": "google"}


def _model_composer(rows, glyph):
    """A current input box immediately before its status, including wrapped drafts."""
    if len(rows) < 3 or not _MODEL_RULE.fullmatch(rows[-1].strip()):
        return False
    for index in range(len(rows) - 3, -1, -1):
        if _MODEL_RULE.fullmatch(rows[index].strip()):
            prompt = re.fullmatch(rf"{glyph}(?:[ \t]+(.*))?", rows[index + 1])
            return bool(prompt and not _NUMBERED_OPTION_RE.match(prompt[1] or ""))
    return False


def _pane_model_from(rows):
    """Read model fields from the current native status, outside the conversation."""
    rows = [row.rstrip() for row in rows if row.strip()]
    if rows and _CLAUDE_MODEL_MODE.fullmatch(rows[-1].strip()):
        rows.pop()
    if not rows:
        return None
    status = rows[-1].strip()
    if _model_composer(rows[:-1], "❯"):
        fields = [field.strip() for field in status.split("|")]
        for model, metric in zip(fields, fields[1:]):
            name = _CLAUDE_MODEL_FIELD.fullmatch(model.removeprefix("[").removesuffix("]"))
            if name and (_CTX_RE.fullmatch(metric) or re.fullmatch(r"5h \d+% left", metric)):
                return f"{name[1].title()} {name[2]}"
    if (footer := _AGY_MODEL_FOOTER.fullmatch(status)) and _model_composer(rows[:-1], ">"):
        model = footer["model"].lower().replace(" ", "-")
        effort = (footer["effort"] or footer["label_effort"] or "").lower()
        return model + "-" + effort if effort and not model.endswith("-" + effort) else model
    return None


def _pane_model_for(pane_model: str | None, program: str | None) -> str | None:
    expected = _HARNESS_MODEL_PROVIDER.get(agent_card.HARNESS_KIND.get(program))
    return pane_model if not expected or _provider_of(pane_model) == expected else None


def _agent_model_fields(pane_model, registered_model, program, *, registered_display=None):
    kind = agent_card.HARNESS_KIND.get(program)
    expected = _HARNESS_MODEL_PROVIDER.get(kind)
    model = _pane_model_for(pane_model, program)
    if expected and _provider_of(registered_model) not in ("", expected):
        registered_model = registered_display = None
    raw = model or registered_model or ""
    display = (_display_model(model) if model else registered_display or _display_model(raw))
    if kind == "antigravity" and re.fullmatch(_AGY_MODEL_ID, raw, re.IGNORECASE):
        label = re.sub(rf"[- ](?:{_AGY_MODEL_EFFORT})$", "", raw, flags=re.IGNORECASE)
        display = label.replace("-", " ").title()
    provider = "" if kind in harness_runtime.HARNESSES else expected or _provider_of(raw or registered_display or program)
    sink_provider = _EVENT_SINK_PROVIDERS.get(program)
    if sink_provider is not None:
        provider = sink_provider
    return {"model": display, "model_raw": raw, "provider": provider}

# 稼働経過時間。work 中: スピナー行の先頭尺。
#   Claude: "(2m 24s · ↓ … tokens …)"（区切り · = U+00B7）
#   Codex : "(1s • esc to interrupt)"（区切り • = U+2022）→ 両方許容。
#   wait 中: 直前ターン要約 "✻ Crunched for 1m 36s" / "Churned for 47s"。
# Claude may put a phase label first: "(running Stop hook · 7s · ↓ 303 tokens)".
_ACTIVE_T_RE = re.compile(
    r"\((?:[^()\n·•]*[·•])?\s*(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(\d+)\s*s\s*[·•]")
# Codex's timed interrupt hint, optionally followed by its exact
# background-terminal summary (same wording as provider_stalls).
_CODEX_INTERRUPT_END_RE = re.compile(
    r"esc to interrupt\)"
    r"(?: · Running hooks)?"
    r"(?: · (?:1 background terminal|(?:[2-9]|[1-9][0-9]+) background terminals)"
    r" running · /ps to view · /stop to close)?$")
# Codex alternates between • and ◦ in terminals without true color.
_CODEX_WORK_GLYPHS = "•▌●◦"
_CODEX_BACKGROUND_WAIT_LABEL = "Waiting for background terminal"
_CODEX_BACKGROUND_WAIT_PREFIX_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}]\s+{_CODEX_BACKGROUND_WAIT_LABEL}\b")
_CODEX_WORK_CLOCK = r"(?:(\d{1,16})h )?(?:([0-5]?\d)m )?([0-5]?\d)s"
_CODEX_NATIVE_WORK_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}] (?:Working|Thinking|Compacting context|{_CODEX_BACKGROUND_WAIT_LABEL}|"
    r"Starting MCP servers(?: \(\d+/\d+\): .+)?) "
    rf"\({_CODEX_WORK_CLOCK} • " + _CODEX_INTERRUPT_END_RE.pattern)
_CODEX_BARE_WORK_RE = re.compile(rf"[{_CODEX_WORK_GLYPHS}] (?:Working|Thinking) \(\d+ ?s\)")
_CODEX_BARE_BACKGROUND_WAIT_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}] {_CODEX_BACKGROUND_WAIT_LABEL} \({_CODEX_WORK_CLOCK}\)")
_CODEX_TRUNCATED_WORK_RE = re.compile(
    rf"^[{_CODEX_WORK_GLYPHS}]\s+(?:Working|Thinking|{_CODEX_BACKGROUND_WAIT_LABEL})(?: \(([^\n]*))?…$")
_CODEX_ELAPSED_PREFIX_RE = re.compile(
    r"\s*(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(?:(\d+)\s*s\s*)?(\d*)\s*")
_LAST_T_RE = re.compile(
    r"\b(?:for|in)\s+(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(\d+)\s*s\b",
    re.IGNORECASE)


def _dur(h: int, m: int, s: int) -> tuple[int, str]:
    """(h,m,s) → (総秒, 表示)。表示は最大2桁単位でコンパクトに。"""
    secs = h * 3600 + m * 60 + s
    if h:
        disp = f"{h}h{m:02d}m"
    elif m:
        disp = f"{m}m{s:02d}s"
    else:
        disp = f"{s}s"
    return secs, disp


def _codex_truncated_work(candidate: str) -> tuple[int | None, str | None] | None:
    """Read an ellipsized status prefix, only after current-block admission."""
    label = _CODEX_TRUNCATED_WORK_RE.fullmatch(candidate)
    if label is None:
        return None
    if label.group(1) is None:
        return None, None
    elapsed, separator, hint = label.group(1).partition('•')
    # Real elapsed labels are short. Bound regex work before optional units
    # can redistribute whitespace, and before converting any captured digits.
    if len(elapsed) > 64:
        return None
    timer = _CODEX_ELAPSED_PREFIX_RE.fullmatch(elapsed.strip())
    if timer is None:
        return None
    h, m, s, incomplete = timer.groups()
    if separator:
        if incomplete or not any(value is not None for value in (h, m, s)):
            return None
        hint = hint.lstrip()
        interrupt = 'esc to interrupt)'
        if not interrupt.startswith(hint):
            if not hint.startswith(interrupt):
                return None
            suffix = hint[len(interrupt):]
            if not ' · '.startswith(suffix):
                background = re.fullmatch(r' · ([1-9]\d*)(?: (.*))?', suffix)
                if background is None:
                    return None
                plural = '' if background.group(1) == '1' else 's'
                expected = f'background terminal{plural} running · /ps to view · /stop to close'
                if not expected.startswith(background.group(2) or ''):
                    return None
    if not any(value is not None for value in (h, m, s)):
        return None, None
    seconds, display = _dur(int(h or 0), int(m or 0), int(s or 0))
    if s is None:
        # A clipped digit has no known unit. Never invent the missing seconds.
        display = (f'{int(h)}h' if h is not None else '')
        if m is not None:
            display += f'{int(m):02d}m' if h is not None else f'{int(m)}m'
    return seconds, display


_RT_TTL = 4.5
_RT_STICKY_KEYS = ("pane_model", "ctx_window")
_rt_cache: dict[str, tuple[float, str, dict]] = {}
_rt_lock = threading.Lock()
# Kept separately so provider-specific evidence does not change runtime parsing.
_provider_captures: dict[str, tuple[str, float, dict]] = {}
_human_wait_captures: dict[str, tuple[str, float, dict]] = {}
# Maps agent name -> (human_wait_generation, active_bool, cleared_epoch_or_None).
_human_wait_screen_state: dict[str, tuple[str, bool, float | None]] = {}
_human_wait_live_generations: dict[str, str] | None = None
_provider_monitor = None
_provider_thread = None
_provider_stop = threading.Event()
_turn_stall_monitor = None
_turn_stall_thread = None
_turn_stall_stop = threading.Event()
_turn_stall_startup = None


def _provider_generation(session: dict) -> str:
    return _runtime_generation(session.get("created"), session.get("session_id")) + ":" + str(session.get("pane_pid", 0))


# A failed launch can leave its pane alive while cleanup is uncertain.
# Match the launch marker, never just the name of a later replacement.
_failed_codex_launches: dict[str, str] = {}


def _remember_failed_codex_launch(name, agent_id, started):
    launch = _card_private_mapping(Path(RUNTIME_DIR) / "codex_launches" / f"{agent_id}.json")
    marker = launch.get("launch_id")
    if (launch.get("agent_name") == name and launch.get("agent_id") == agent_id
            and isinstance(marker, str) and marker and isinstance(launch.get("expected_at"), (int, float))
            and launch["expected_at"] >= started):
        with _rt_lock:
            _failed_codex_launches[name] = marker


def _human_wait_generation(session: dict) -> str:
    return _provider_generation(session) + ":" + str(session.get("server_pid", ""))


def _provider_stall_view(name: str, session: dict):
    if _provider_monitor is None:
        return None
    return _provider_monitor.view(name, _provider_generation(session))


def _provider_stall_state(name: str, session: dict):
    if _provider_monitor is None:
        return None
    return _provider_monitor.state(name, _provider_generation(session))


def _provider_capacity_now(name: str, session: dict) -> bool:
    """The current Codex pane is still showing the capacity error."""
    with _rt_lock:
        captured = _provider_captures.get(name)
    if not captured:
        return False
    generation, at, evidence = captured
    if generation != _runtime_generation(session.get("created"), session.get("session_id")):
        return False
    if time.monotonic() - at > 30:
        return False
    return isinstance(evidence, dict) and evidence.get("state") == "capacity"


# PARENT_AGENT is set when a session is created and never changes during it, so
# a parent that was found is kept for that session generation. An empty or
# failed answer is never kept: the stop monitor settles "no parent" on its own
# second capture and does not retry, so a parent that appears late must still be
# seen on the next sample.
_parent_env_memo: dict[str, tuple[str, str]] = {}
_parent_env_lock = threading.Lock()


def _stall_parent(name: str, generation: str) -> str | None:
    with _parent_env_lock:
        hit = _parent_env_memo.get(name)
        if hit and hit[0] == generation:
            return hit[1]
    env = _tmux_observed(["show-environment", "-t", "=" + name, "PARENT_AGENT"])
    if env is None:
        return None
    env = env.strip()
    if env in ("", "-PARENT_AGENT"):
        return ""
    if not env.startswith("PARENT_AGENT="):
        return None
    parent = env.removeprefix("PARENT_AGENT=")
    if parent:
        with _parent_env_lock:
            _parent_env_memo[name] = (generation, parent)
    return parent


def _agy_confirmation_pending(name: str, session: dict) -> bool:
    """True when Antigravity's own statusLine reports a pending tool confirmation."""
    if not _valid(name):
        return False
    pid = session.get("tmux_pid") or session.get("server_pid")
    sid, created = session.get("session_id"), session.get("created")
    if not (pid and sid and created is not None):
        return False
    identity = f"{name}|{sid}|{created}|{pid}"
    status = _card_private_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{name}.agy-status.json")
    return status.get("tmux") == identity and status.get("tool_confirmation_pending") is True


@_with_registration_batch
def _provider_stall_samples(human_samples=None):
    global _human_wait_live_generations
    samples = []
    # Each monitor tick needs a fresh inventory, including when a session name
    # is reused. Older installations can still use the ordinary tmux reads.
    if _display_tmux_identity() is None:
        sessions = tmux_state()
        complete = bool(sessions) or mail_signals.session_names() is not None
    else:
        sessions, complete = _observe_display_tmux()
        if not complete:
            # A session with no matching pane witness cannot supply evidence.
            sessions = {name: row for name, row in sessions.items() if row["pane_pid"]}
    _human_wait_live_generations = (
        {sname: _human_wait_generation(srow) for sname, srow in sessions.items()} if complete else None
    )
    try:
        agents, _ = agentmail_state(instruction_names=())
    except TypeError:
        agents, _ = agentmail_state()
    tree = _process_tree_snapshot() if agents else None
    for name, session in sessions.items():
        agent = agents.get(name)
        program = agent.get("program") if agent else None
        native = human_wait.PROGRAMS.get(program)
        if not native or (native != "codex" and human_samples is None):
            continue
        try:
            if not _tmux_row_state(name, session, agent, tree)[2]:
                continue
            parent = _stall_parent(name, _provider_generation(session))
            if parent is None:
                continue
            human = human_samples is not None and session.get("mail_disabled") != "1"
            if not human and native != "codex":
                continue
            registration = (_codex_registration(name) if native == "codex"
                            else _resume_registration(name, {program}))
            if not registration:
                continue
            args = (name, session.get("created"), session.get("session_id"))
            if program in harness_runtime.HARNESSES:
                _native_context_runtime(*args, program)
            else:
                _agent_runtime(*args)
            with _rt_lock:
                captured = _provider_captures.get(name)
                observed = _human_wait_captures.get(name)
                cached_rt = _rt_cache.get(name)
            generation = _runtime_generation(session.get("created"), session.get("session_id"))
            owner = dict(name=name, agent_id=registration["agent_id"],
                         project_key=registration["project_key"], parent=parent)
            if native == "codex" and captured and captured[0] == generation:
                samples.append(dict(**owner, generation=_provider_generation(session),
                                    capture_id=captured[1], evidence=captured[2]))
            if human and observed and observed[0] == generation:
                evidence = observed[2].get(native)
                act = cached_rt[2].get("act_state") if (cached_rt and cached_rt[1] == generation) else None
                idle_composer = act == "wait" and evidence == "clear"
                if (native == "agy" and not isinstance(evidence, human_wait.Screen)
                        and not idle_composer and _agy_confirmation_pending(name, session)):
                    evidence = human_wait.Screen("approval", ("Tool confirmation pending",))
                human_samples.append(dict(**owner, generation=_human_wait_generation(session),
                                          program=program, capture_id=observed[1],
                                          human_wait=evidence))
        except Exception:
            logging.warning("Provider-stop sample unavailable for %s", name)
    with _parent_env_lock:
        for gone in set(_parent_env_memo) - set(sessions):
            del _parent_env_memo[gone]
    return samples


def _child_observation_mail(row: dict, subject: str, body: str, *, human=False,
                            stalled=False) -> str:
    """Revalidate lineage and use the child's canonical owner material."""
    name, parent = row["name"], row["parent"]
    peer_parent = agent_card.peer_parent_address(parent)
    if not _valid(name) or not (_valid(parent) or peer_parent) or parent == name:
        return "parent_unverified"
    session = tmux_state().get(name)
    generation = _human_wait_generation if human else _provider_generation
    if not session or generation(session) != row["generation"] or (human and session.get("mail_disabled") == "1"):
        return "parent_unverified"
    if human and "human_wait" in row and session.get("codex_launch_id"):
        with _rt_lock:
            if _failed_codex_launches.get(name) == session["codex_launch_id"]:
                return "launch_failed"
    env = _tmux(["show-environment", "-t", "=" + name, "PARENT_AGENT"]).strip()
    if env != "PARENT_AGENT=" + parent:
        return "parent_unverified"
    program = row["program"] if human or stalled else "codex"
    registration = (_resume_registration(name, {program}) if human or stalled
                    else _codex_registration(name))
    if not registration or registration["agent_id"] != row["agent_id"] or registration["project_key"] != row["project_key"]:
        return "parent_unverified"
    parents = None if human or stalled else {"codex", "codex-cli", "claude", "claude-code"}
    if not peer_parent and not _resume_registration(parent, parents):
        return "parent_unverified"
    try:
        module = _child_resume_module()
        state = module._load_state(Path(RUNTIME_DIR) / "child-agents" / (name + ".json"))
        module._validate_identity(state, agent_name=name, agent_id=row["agent_id"],
                                  project_key=row["project_key"], program=program)
        token = _runtime_agent_token(name)
        if human and state.get("launch_origin") != "child":
            return "parent_unverified"
        if state.get("parent_agent") != parent or not token or not secrets.compare_digest(token, state.get("registration_token", "")):
            return "parent_unverified"
    except Exception:
        return "parent_unverified"
    recipient = f"@{parent}" if peer_parent else parent
    result = _mcp_call("send_message", dict(project_key=row["project_key"],
        sender_name=name, sender_token=token, to=[recipient], importance="high",
        subject=subject, body_md=body), timeout=15 if peer_parent else 3)
    # An HTTP failure may occur after Mail commits. Never create a second send.
    if result.get("ok"):
        data = result.get("data")
        if not isinstance(data, dict):
            return "delivery_unknown"
        if "error" in data or data.get("errors"):
            return "failed"
        deliveries = data.get("deliveries")
        if (data.get("verified_sender") is not True or type(data.get("count")) is not int
                or data["count"] != 1 or not isinstance(deliveries, list) or len(deliveries) != 1
                or not isinstance(deliveries[0], dict)):
            return "delivery_unknown"
        payload = deliveries[0].get("payload")
        if "error" in deliveries[0] or (isinstance(payload, dict) and "error" in payload):
            return "failed"
        return "sent" if isinstance(payload, dict) and payload else "delivery_unknown"
    return "failed" if result.get("rejected") else "delivery_unknown"


def _provider_stall_send(row: dict, event: dict) -> str:
    claim = turn_stalls.claimed(Path(RUNTIME_DIR) / "turn-stalls.json",
                                row["name"], event["since"], window=25)
    if claim and claim.get("notification_status") == "sent":
        return "sent"
    return _child_observation_mail(row, f"{row['name']} が model の容量エラーで停止",
                                   provider_stalls.message(event))


def _stalled_turn_send(row: dict) -> str:
    return _child_observation_mail(row, *turn_stalls.message(row), stalled=True)


def _stalled_turn_samples(rows=None) -> list[dict]:
    """Rows #680 already marked stalled, with their current owner material."""
    sessions = tmux_state()
    if rows is None and not sessions:
        return []
    samples = []
    for row in build_agents(defer_history=True) if rows is None else rows:
        if row.get("act_state") != "stalled" or row.get("stall_at") is None:
            continue
        name, session = row.get("name"), sessions.get(row.get("name"))
        if not _valid(name) or not session:
            continue
        if rows is not None and row.get("created") != session.get("created"):
            continue
        program = row.get("program") or ""
        registration = _resume_registration(name, {program} if program else None)
        if not registration:
            continue
        # A Codex capacity stop already has its own single parent Mail.  Never
        # announce the same stop twice, including while that claim is pending.
        if program in ("codex", "codex-cli") and _provider_capacity_now(name, session):
            continue
        capacity = _provider_stall_state(name, session)
        if capacity:
            seen = capacity.get("since") or capacity.get("first_seen")
            # Only the same stop can suppress the turn notice.  A wider window
            # would drop a different stop that happened soon afterwards.
            if (type(seen) in (int, float)
                    and row["stall_at"] - 10 <= seen <= row["stall_at"] + 30):
                continue
        samples.append(dict(name=name, parent=row.get("parent_agent") or "",
                            generation=_provider_generation(session), program=program,
                            agent_id=registration["agent_id"],
                            project_key=registration["project_key"],
                            stall_at=row["stall_at"],
                            reason_code=row.get("stall_reason_code") or "unknown",
                            reason=row.get("stall_reason") or "",
                            reset=row.get("stall_reset") or ""))
    return samples


def _human_wait_send(row, screen):
    return _child_observation_mail(row, *screen.message(row["name"]), human=True)


def _local_sticker_machine_label() -> str:
    tag = "Mac" if sys.platform == "darwin" else "WSL" if _is_wsl() else "Linux" if sys.platform.startswith("linux") else sys.platform
    label = str((_load_peer_snapshot_config() or {}).get("self_label") or "").strip()
    return f"{tag}/{label}" if label and len(label) <= 32 and label.isprintable() and label.casefold() != tag.casefold() else tag


def _sticker_rpc(project: str, name: str, req_id: str, timeout: int, **fields) -> tuple[str, bool]:
    token = _runtime_agent_token(name) if (_valid(name) and project and req_id) else None
    if not token:
        return "sender_unavailable", False
    payload = dict(project_key=project, sender_name=name, sender_token=token, request_id=req_id, **fields)
    result = _mcp_call("send_sticker", payload, require_sender_token=True, timeout=timeout)
    data = result.get("data")
    if not result.get("ok") or not isinstance(data, dict):
        return ("failed" if result.get("rejected") else "unconfirmed"), False
    status = data.get("status")
    return (status if isinstance(status, str) and status else "unconfirmed"), bool(data.get("stored"))


def _human_wait_sticker_close(project: str, name: str, req_id: str) -> str:
    status, _ = _sticker_rpc(project, name, req_id, 5, question="Close", close=True)
    return "unconfirmed" if status == "failed" else status


def _human_wait_sticker_send(row: dict, screen, req_id: str) -> str:
    """Show one sticker for a verified parentless agent."""
    name, project = row["name"], row["project_key"]
    session = tmux_state().get(name) if _valid(name) and not row.get("parent") else None
    if not session or _human_wait_generation(session) != row["generation"] or session.get("mail_disabled") == "1":
        return "parent_unverified"
    env = _tmux_observed(["show-environment", "-t", "=" + name, "PARENT_AGENT"])
    reg = _resume_registration(name, {row["program"]}) if env is not None and env.strip() in ("", "-PARENT_AGENT") else None
    if not reg or reg["agent_id"] != row["agent_id"] or reg["project_key"] != project:
        return "parent_unverified"
    question, detail = screen.sticker(name, _local_sticker_machine_label())
    status, stored = _sticker_rpc(project, name, req_id, 10, question=question, detail=detail, color="coral")
    if status not in human_wait.STICKER_KEEP_STATUSES and stored:
        _human_wait_sticker_close(project, name, req_id)
    return status


def _notify_stuck_mail_operator(name: str) -> str:
    title = "ORRERY Mail delayed"
    body = f"A Mail notification is still in {name}'s terminal input."
    if sys.platform == "darwin":
        command = ["/usr/bin/osascript", "-e", "on run argv", "-e",
                   "display notification (item 2 of argv) with title (item 1 of argv)",
                   "-e", "end run", "--", title, body]
    elif notifier := shutil.which("notify-send"):
        command = [notifier, title, body]
    else:
        return "desktop_unavailable"
    try:
        result = subprocess.run(command, capture_output=True, timeout=3)
    except OSError:
        return "desktop_unavailable"
    except subprocess.TimeoutExpired:
        return "desktop_unknown"
    return "desktop" if result.returncode == 0 else "desktop_unavailable"


def _mail_read(signal):
    """The recipient's read receipt, or None when it cannot be read."""
    key = signal.message_key
    if not isinstance(key, str) or not key.isdigit():
        return None
    try:
        return _MAIL_READ_STATE["read_state"](signal.agent, int(key), database=DB_PATH)
    except (OSError, ValueError, TypeError):
        return None


def _live_stuck_mail_drafts(signals, state, now):
    drafts = list(mail_signals.stuck_drafts(signals, state, now))
    sessions = tmux_state() if drafts else {}
    for key, signal, episode in drafts:
        name = signal.agent
        session = sessions.get(name)
        if not _valid(name) or not session or session.get("mail_disabled") == "1":
            continue
        owner = f"{session.get('server_pid')}:{session.get('pane_pid')}"
        if owner == episode.get("pane_owner"):
            yield key, signal, episode, session


def _stuck_notices_path():
    return Path(NOTIFY_STATE_FILE).with_name("stuck-mail-notices.json")


@contextlib.contextmanager
def _stuck_notices():
    """One open notice per recipient, kept until its terminal takes Mail again."""
    path = _stuck_notices_path()
    with provider_stalls.locked_events(path) as (rows, saved):
        yield rows
        if rows:
            provider_stalls.save_events(path, rows, saved)
        else:  # Still under the lock. Without the file, an idle scan returns early.
            path.unlink(missing_ok=True)


def _notify_stuck_mail(name, *, subject, body, now):
    """Tell a person once per stop, however many notifications it holds back."""
    # Stopped before the result is saved, the next dashboard sends it again.
    row = dict(at=int(now), seen=now, retry_at=now + 60, request="stuck-" + secrets.token_hex(8),
               subject=subject, body=body)
    with _stuck_notices() as rows:
        if name in rows:
            return
        rows[name] = row  # Commit before a call whose result could be lost.
    _deliver_stuck_notice(name, row, now)


def _deliver_stuck_notice(name, row, now):
    status = _send_stuck_mail_notice(name, subject=row["subject"], body=row["body"], request=row["request"])
    if status != row.get("status"):
        logging.warning("Stuck Mail notification for %s: %s", name, status)
    mail, _, sticker = status.partition("/desktop_unavailable/")
    # A repeated sticker request is safe. Mail is repeated only if it was refused.
    retry = sticker and sticker != "shown" and mail in ("failed", "parent_unverified")
    with _stuck_notices() as rows:
        if name in rows:
            rows[name].update(status=status, sticker=bool(sticker), retry_at=now + 60 if retry else None)


def _review_stuck_notices(signals, state, now, drafts=None):
    """Retry a notice nobody could receive, and close one whose stop has ended."""
    with _stuck_notices() as rows:
        notices = dict(rows)
    if not notices:
        return
    blocked, sessions = {}, tmux_state()
    pending, resolved = drafts or ({}, {})
    waiting = [(signal.agent, entry["editor_blocked_since_epoch"]) for _, signal, entry in
               mail_signals.stalled_attempts(signals, state, now, read_receipt=_mail_read)]
    waiting += [(signal.agent, episode["since"]) for _, signal, episode, _ in
                _live_stuck_mail_drafts(signals, state, now)]
    for name, since in waiting:
        blocked[name] = min(since, blocked.get(name, since))
    for name, row in notices.items():
        delivered = max((entry.get("last_success_epoch") or 0 for entry in state.values()
                         if isinstance(entry, dict) and entry.get("agent") == name), default=0)
        delivered = delivered if delivered >= row["at"] else 0
        mail_blocked = name in sessions and name in blocked and not (delivered and blocked[name] >= delivered)
        if name in pending or mail_blocked:
            with _stuck_notices() as rows:
                rows[name]["seen"] = now
            if row.get("retry_at") and now >= row["retry_at"]:
                _deliver_stuck_notice(name, row, now)
            continue
        # An empty queue alone is no proof: fetch_inbox also empties it.
        # A missing session is none either: a failed tmux read looks the same.
        if (not delivered and resolved.get(name, 0) < row["at"]
                and now - row["seen"] <= mail_signals.STALLED_OBSERVATION_TTL):
            continue
        closed = row.get("sticker") is False or _human_wait_sticker_close(
            _project_key(), name, row["request"]) in {"closed", "not_found", "sender_unavailable"}
        # A close that never succeeds must not hold back the next notice for good.
        if not closed and now - row["seen"] <= 2 * mail_signals.STALLED_OBSERVATION_TTL:
            continue
        with _stuck_notices() as rows:
            rows.pop(name, None)


def _send_stuck_mail_notice(name, *, subject, body, request):
    """Tell the parent, else the desktop, else a sticker."""
    session = tmux_state().get(name)
    if not _valid(name) or not session or session.get("mail_disabled") == "1":
        return "no_session"
    generation = _human_wait_generation(session)
    parent = _stall_parent(name, generation)
    registration = _resume_registration(name, None) if parent else None
    status = "parent_unverified"
    if registration:
        row = dict(name=name, parent=parent, generation=generation, **registration)
        status = _child_observation_mail(row, subject, body, human=True)
    if status != "sent":
        status = f"{status}/{_notify_stuck_mail_operator(name)}"
        if status.endswith("/desktop_unavailable"):
            # WSL has no desktop notifier. Without this, nobody would be told.
            sticker, _stored = _sticker_rpc(_project_key(), name, request, 10,
                                            question=subject[:120], detail=body[:240], color="coral")
            status = f"{status}/{sticker}"
    return status


def _record_human_wait_screens(humans, *, now: float | None = None):
    """Track sessions currently on a screen handled by human_wait (child Mail or parentless sticker)."""
    seen_at = time.time() if now is None else now
    active = {
        row["name"]: row["generation"] for row in humans
        if isinstance(row.get("human_wait"), human_wait.Screen)
        and (row.get("parent") or row["human_wait"].kind != "quota_limit")
    }
    with _rt_lock:
        for name, (gen, was_active, cleared_at) in list(_human_wait_screen_state.items()):
            if name in active:
                continue
            if was_active:
                _human_wait_screen_state[name] = (gen, False, seen_at)
            elif cleared_at is None or seen_at - cleared_at > mail_signals.STALLED_OBSERVATION_TTL:
                del _human_wait_screen_state[name]
        for name, gen in active.items():
            _human_wait_screen_state[name] = (gen, True, None)


def _human_wait_owns_no_input(agent: str, session: dict, items: list) -> bool:
    """True when human_wait owns this child's screen (or just cleared before the watcher retried)."""
    with _rt_lock:
        state = _human_wait_screen_state.get(agent)
    if not state or state[0] != _human_wait_generation(session):
        return False
    _gen, active, cleared_at = state
    if active:
        return True
    latest_attempt = max(int(entry.get("last_attempt_epoch") or 0) for _, entry in items)
    return cleared_at is not None and latest_attempt <= cleared_at


def _draft_registration_matches(name, ref):
    row = _resume_registration(name, None)
    return (_INSTANCE_SCOPE is not None and row is not None
            and _INSTANCE_SCOPE.mail_instance_id == ref.get("mail_instance_id")
            and row["agent_id"] == ref.get("mail_agent_id"))


def _recover_pasted_drafts(now):
    directory = Path(RUNTIME_DIR) / "draft-recovery-v1"
    if not directory.is_dir() or not any(directory.glob("*.json")):
        return {}, {}
    consumer = _legacy_tmux_consumer()
    if not hasattr(consumer, "recover_drafts"):
        return {}, {}
    with _rt_lock:
        blocked = {name for name, (_, active, _) in _human_wait_screen_state.items() if active}
    waiting, resolved = consumer.recover_drafts(RUNTIME_DIR, now, blocked, _draft_registration_matches)
    for name, since in waiting.items():
        if name in blocked:
            continue
        _notify_stuck_mail(name, now=now, subject=f"{name} の入力欄を確認してください",
                           body=f"{time.strftime('%H:%M:%S', time.localtime(since))} の送信を確認できません。"
                                "端末に残った文と送信履歴を確認してください。")
    return waiting, resolved


_last_recovery_warning = 0


def _scan_stuck_mail_drafts():
    global _last_recovery_warning
    now = time.time()
    try:
        drafts = _recover_pasted_drafts(now)
    except (OSError, RuntimeError, ValueError) as exc:
        drafts = {}, {}
        if now - _last_recovery_warning >= 60:
            logging.warning("Draft recovery unavailable (%s)", type(exc).__name__)
            _last_recovery_warning = now
    state = mail_signals.read_notification_state(NOTIFY_STATE_FILE)
    noticed = _stuck_notices_path().exists()
    if not noticed and not any(isinstance(entry, dict) and (
            entry.get("owned_draft")
            or (entry.get("wait_count") or 0) >= mail_signals.STALLED_WAIT_COUNT)
            for entry in state.values()):
        return
    signals = mail_signals.inventory(_signal_agent_dirs())
    if noticed:
        _review_stuck_notices(signals, state, now, drafts)
    for key, signal, episode, session in _live_stuck_mail_drafts(signals, state, now):
        if _mail_read(signal) == "read":
            continue
        if episode.get("alert_claimed"):
            continue
        name = signal.agent
        if not mail_signals.claim_draft_alert(NOTIFY_STATE_FILE, key, signal, episode, now):
            continue
        _notify_stuck_mail(
            name, now=now,
            subject=f"{name} の Mail 通知が端末入力欄に滞留",
            body="Mail 通知が宛先の端末入力欄に 3 分以上残っています。"
                 "Dashboard または Cockpit で宛先を確認できます。")
    sessions = tmux_state()
    recipients = {}
    for key, signal, entry in mail_signals.stalled_attempts(
            signals, state, now, read_receipt=_mail_read):
        if entry.get("owned_draft"):
            # The ownership path above reports the same episode.
            continue
        session = sessions.get(signal.agent)
        if (not _valid(signal.agent) or not session
                or session.get("mail_disabled") == "1"):
            continue
        recipients.setdefault(signal.agent, []).append((signal, entry))
    for agent, items in recipients.items():
        order = {'draft': 0, 'fit': 1, 'no_input': 2, 'unconfirmed': 3}
        ranked = sorted(items, key=lambda item: order[mail_signals.stalled_kind(item[1])])
        signal, entry = ranked[0]
        kind = mail_signals.stalled_kind(entry)
        if kind == 'no_input' and _human_wait_owns_no_input(agent, sessions[agent], items):
            continue
        episode = min(item["editor_blocked_since_epoch"] for _, item in items)
        # One notice per recipient for the whole unresolved episode, even when
        # several of its notifications failed independently.
        pending = {item.message_key for item in signals if item.agent == agent and _mail_read(item) != "read"}
        if not mail_signals.update_stalled_alert(NOTIFY_STATE_FILE, agent, episode, now, pending):
            continue
        reason = entry.get("wait_reason") or "unknown"
        since_text = datetime.fromtimestamp(episode).astimezone().isoformat(timespec="seconds")
        if kind == 'draft':
            subject = f"{agent} の端末入力欄に未送信の Mail 通知が残っています"
            body = ("Mail の通知が端末入力欄に残ったままで、送信を確認できません。"
                    f"理由: {reason}、停止開始: {since_text}。"
                    "Dashboard または Cockpit で宛先を確認できます。")
        elif kind == 'fit':
            subject = f"{agent} の Mail 通知が入力欄に収まらず届いていません"
            body = ("Mail の通知が端末の入力欄に収まらず、送信できません。"
                    f"理由: {reason}、停止開始: {since_text}。"
                    "入力欄を広げるか、通知を短くしてください。"
                    "Dashboard または Cockpit で宛先を確認できます。")
        elif kind == 'no_input':
            subject = f"{agent} の端末で入力欄が開かず Mail 通知が届いていません"
            body = ("端末の入力欄が見つからない、または別の画面で止まっているため Mail 通知を送れていません。"
                    f"理由: {reason}、停止開始: {since_text}。"
                    "Dashboard または Cockpit で宛先を確認できます。")
        else:
            subject = f"{agent} の Mail 通知が届いたか確かめられません"
            body = ("Mail の通知を端末へ送りましたが、届いたか確認できません。"
                    f"理由: {reason}、停止開始: {since_text}。入力欄は空です。"
                    "Dashboard または Cockpit で宛先を確認できます。")
        _notify_stuck_mail(agent, subject=subject, body=body, now=now)


def _start_provider_stall_monitor():
    global _provider_monitor, _provider_thread
    if os.name == "nt" or _provider_monitor is not None:
        return
    _provider_stop.clear()
    _provider_monitor = provider_stalls.Monitor(Path(RUNTIME_DIR) / "provider-stalls.json",
        _provider_stall_send, session_names=mail_signals.session_names)
    waits = human_wait.Monitor(Path(RUNTIME_DIR) / "human-waits.json", _human_wait_send,
        sticker_send=_human_wait_sticker_send, sticker_close=_human_wait_sticker_close)

    def observe():
        global _human_wait_live_generations
        humans = []
        _human_wait_live_generations = None
        capacity = _provider_stall_samples(humans)
        try:
            waits.tick(humans, live_generations=_human_wait_live_generations)
        except (OSError, ValueError):
            logging.exception("Human-wait observation failed")
            with _rt_lock:
                _human_wait_screen_state.clear()
        else:
            _record_human_wait_screens(humans)
        try:
            _scan_stuck_mail_drafts()
        except (OSError, ValueError):
            logging.exception("Stuck Mail draft observation failed")
        return capacity

    _provider_thread = threading.Thread(target=_provider_monitor.run,
        args=(observe, _provider_stop), name="provider-stalls", daemon=True)
    _provider_thread.start()
    _start_turn_stall_monitor()


@atexit.register
def _stop_provider_stall_monitor():
    _provider_stop.set()
    if _provider_thread and _provider_thread is not threading.current_thread():
        _provider_thread.join(timeout=4)


def _start_turn_stall_monitor():
    global _turn_stall_monitor, _turn_stall_thread, _turn_stall_startup
    if os.name == "nt" or _turn_stall_monitor is not None:
        return
    _turn_stall_stop.clear()
    _turn_stall_monitor = turn_stalls.Monitor(Path(RUNTIME_DIR) / "turn-stalls.json",
                                              _stalled_turn_send)
    startup = _turn_stall_startup = _TurnStallStartup()

    def run():
        global _turn_stall_startup
        nonlocal startup
        while not _turn_stall_stop.is_set():
            grace = 0
            try:
                rows = None
                if startup is not None:
                    try:
                        rows, grace = startup.first_rows(_turn_stall_stop)
                    finally:
                        if _turn_stall_startup is startup:
                            _turn_stall_startup = None
                        startup = None
                if not _turn_stall_stop.is_set():
                    samples = _stalled_turn_samples() if rows is None else _stalled_turn_samples(rows)
                    _turn_stall_monitor.tick(samples)
            except Exception:
                logging.exception("Stalled-turn observation failed")
            rows = None
            # Give the first request a head start without adding the grace
            # period to the two observations needed to confirm a stop.
            _turn_stall_stop.wait(_TURN_STALL_INTERVAL - grace)

    _turn_stall_thread = threading.Thread(target=run, name="stalled-turns", daemon=True)
    try:
        _turn_stall_thread.start()
    except Exception:
        _turn_stall_startup = None
        raise


@atexit.register
def _stop_turn_stall_monitor():
    global _turn_stall_startup
    _turn_stall_stop.set()
    startup, _turn_stall_startup = _turn_stall_startup, None
    if startup is not None:
        startup.stop()
    if _turn_stall_thread and _turn_stall_thread is not threading.current_thread():
        _turn_stall_thread.join(timeout=4)


def _model_screen_rows(text):
    rows = normalize_terminal(text).splitlines()[-45:]
    fenced_rows = _pane_fenced_rows(rows)
    return rows[max(fenced_rows, default=-1) + 1:]


def _notice_rows(rows, fenced_rows, start, pattern, *, limit, marker="⚠", wrapped_only=False):
    """Identify complete native diagnostics with adjacent indented continuations."""
    matched = set()
    for index in range(start, len(rows)):
        joined = rows[index].rstrip()
        if index in fenced_rows or not joined.lstrip().startswith(marker):
            continue
        end = index if not wrapped_only and pattern.fullmatch(joined) else None
        for continuation in range(index + 1, min(index + limit, len(rows))):
            row = rows[continuation].rstrip()
            if continuation in fenced_rows or not row.startswith((" ", "\t")):
                break
            joined += " " + row.lstrip()
            if pattern.fullmatch(joined):
                end = continuation
        if end is not None:
            matched.update(range(index, end + 1))
    return matched


def _activity_boundary(value):
    """Visible prompts, replies and controls interrupt a decoration or draft."""
    return (value.startswith(("⏺", "❯", "›", "»", ">", "```", "~~~", "Hooks need review",
                              "Run this command?", "Allow calling this tool?", "Allow access to this URL?"))
            or value.lower().startswith(("esc to ", "enter to ", "↑/↓"))
            or _NUMBERED_OPTION_RE.match(value) or _ASK_Q_RE.match(value)
            or _QUESTION_RE.search(value) or _ASK_CODEX_RE.match(value))


def _claude_wrapped_progress(label):
    task, ellipsis, progress = label.partition("…")
    if ellipsis and _WORK_CLAUDE_TASK_RE.fullmatch(task + ellipsis):
        return _CLAUDE_WRAPPED_PROGRESS.fullmatch(progress.strip())
    return None


def _agy_runtime_activity(lines, fenced_rows):
    """Read an Antigravity status only at a complete current composer."""
    start = max(0, len(lines) - 20)
    rows = [(index, lines[index].rstrip())
            for index in range(start, len(lines)) if lines[index].strip()]
    if not rows:
        return None
    footer_index, footer = rows.pop()
    status = _AGY_MODEL_FOOTER.fullmatch(footer.strip())
    if not status or not status["mode"]:
        return None
    if rows and rows[-1][1].strip() in _AGY_CONTROL_HINTS:
        rows.pop()
    if not rows or not _AGY_RULE.fullmatch(rows[-1][1].strip()):
        return None
    _, lower_rule = rows.pop()
    timers = _notice_rows(lines, fenced_rows, start, _AGY_TIMER, limit=3, marker="●")
    if rows and rows[-1][0] in timers:
        while rows and rows[-1][0] in timers:
            rows.pop()
        if not rows or not _AGY_RULE.fullmatch(rows[-1][1].strip()):
            return None
        _, lower_rule = rows.pop()
    # Keep the border's column and start at the outermost eligible pair.
    for offset in range(1, len(rows)):
        upper_index, upper_rule = rows[offset - 1]
        prompt_index, row = rows[offset]
        if (upper_rule != lower_rule or prompt_index != upper_index + 1
                or upper_index in fenced_rows or prompt_index in fenced_rows):
            continue
        prompt = _AGY_PROMPT.fullmatch(row)
        if prompt is None:
            continue
        if _NUMBERED_OPTION_RE.match(prompt[1] or ""):
            # A past menu has a continuation before the next divider.
            if offset + 1 < len(rows):
                next_index, next_row = rows[offset + 1]
                next_row = next_row.strip()
                if next_index not in fenced_rows and (
                    _AGY_MENU_CONTINUATION_RE.fullmatch(next_row)
                    or (next_row.lower().startswith("esc to cancel  ")
                        and (approval_footer := _AGY_MODEL_FOOTER.fullmatch(next_row))
                        and approval_footer["mode"] and approval_footer["effort"])
                ):
                    continue
            return None
        break
    else:
        return None
    if any(index in fenced_rows for index in range(prompt_index, footer_index + 1)):
        return None
    for index, draft in rows[offset + 1:]:
        value = draft.strip()
        if quote := _AGY_PROMPT.fullmatch(value):
            value = quote[1] or ""
        if (_AGY_RULE.fullmatch(value) or index in timers
                or _AGY_WORK.fullmatch(value) or _activity_boundary(value)):
            return None
    del rows[offset:]
    # A top border, a native timer, and agy's tip row can sit between the
    # spinner and prompt.
    for index, row in reversed(rows[-5:]):
        if index in fenced_rows:
            break
        if _AGY_RULE.fullmatch(row.strip()) or index in timers or _AGY_TIP.fullmatch(row):
            continue
        if _AGY_WORK.fullmatch(row):
            return "work", row
        break
    return "wait", ""


def _runtime_activity(text: str, *, unknown="wait") -> tuple[str | None, str]:
    """Read the current control block; historical controls never outrank it.

    An ordinary composer follows a live spinner too, so it is not by itself
    proof of waiting. Keep the adjacent work block, including wrapped Claude
    task labels, but not a spinner above a later reply or completed control.
    This is display observation only; compact admission uses terminal_state.
    """
    lines = text.splitlines()
    fenced_rows = _pane_fenced_rows(lines)
    if agy := _agy_runtime_activity(lines, fenced_rows):
        return agy

    def rule(line):
        # Newer Claude Code may label the input border with the session name
        # ("──── Name ─"); that label is still border, not reply content.
        return re.fullmatch(r"[─━]{8,}(?: +[^─━\s][^\n]*? +[─━]+)?", line.strip()) is not None

    def usage_footer(line):
        # Usage windows describe account limits, not context usage or model
        # telemetry. Recognize the whole footer only as composer chrome.
        percent = r"(?:100|[1-9]?\d)"
        return re.fullmatch(
            rf"\s*\[(?:Opus|Sonnet|Haiku)\s+\d+(?:\.\d+)?\]\s*\|\s*"
            rf"5h\s+{percent}%\s+left\s*\|\s*7d\s+{percent}%\s+left\s*",
            line, re.IGNORECASE) is not None

    def mode_footer(line):
        # Claude's built-in footer also identifies a composer when no custom
        # statusLine is configured. Only recognize the known mode labels.
        if line.strip() == "⏸ manual mode on · ? for shortcuts · ← for agents":
            return True
        return re.fullmatch(
            r"\s*⏵⏵\s+(?:auto mode|accept edits) on"
            r"(?:\s+\(shift\+tab to cycle\))?(?:\s+·\s+.*)?\s*",
            line) is not None

    def interrupt_control(line):
        # A narrow mode footer clips the hint ("esc to int…"). Only a whole
        # segment of a recognized mode footer is read, so prose mentioning the
        # hint does not count. "esc to" is the shortest prefix accepted.
        for segment in (part.strip() for part in line.split(" · ")):
            if segment == "esc to interrupt":
                return True
            body = segment.rstrip("…. ")
            if (segment.endswith(("…", "...")) and len(body) >= 6
                    and "esc to interrupt".startswith(body)):
                return True
        return False

    def clipped_status(line):
        return _CLIPPED_CTX_STATUS_RE.search(line) is not None

    def without_claude_task_list(rows):
        # Only a complete list at the end of the pane belongs to the mode
        # footer. Later output must still invalidate an old interrupt hint.
        main = next((i for i, row in enumerate(rows) if row.rstrip() == "  ⏺ main"), None)
        if main is None:
            return rows
        footer = next((row.rstrip() for row in reversed(rows[:main]) if row.strip()), "")
        tasks = [row.rstrip() for row in rows[main + 1:] if row.strip()]
        if (mode_footer(footer) and footer.endswith(" · ↓ to manage")
                and tasks and all(_CLAUDE_CHILD_TASK.fullmatch(row) for row in tasks)):
            return rows[:main]
        return rows

    def status_boundary(value):
        return (_activity_boundary(value) or value.startswith(("●", "•"))
                or (value and _is_activity_glyph(value[0])
                    and ("…" in value or _LAST_T_RE.search(value))))

    def chrome(line):
        row = line.strip()
        if row.startswith("⚠") or status_boundary(row):
            return False
        if _CODEX_MODEL_FOOTER_RE.match(row) and not codex_inline_weekly_valid(row):
            return False
        return (not row or rule(row) or bool(_STATUSLINE_HINT_RE.search(row))
                or clipped_status(row) or usage_footer(row) or mode_footer(row)
                or _CODEX_WEEKLY_CONTINUATION_RE.fullmatch(row) is not None
                or row.startswith(("? for shortcuts", "⏵", "←", "→")))

    def claude_footer(row):
        return usage_footer(row) or mode_footer(row) or any(
            _CTX_RE.fullmatch(field) or (field.startswith("ctx:") and clipped_status(field))
            for field in (part.strip() for part in row.split("|"))
        )

    def claude_warnings(start):
        # Accept a bounded block only between the lower rule and a real
        # footer. Every continuation belongs to an indented warning head.
        warning = set()
        indent = None
        for index in range(start, min(start + 9, len(lines))):
            row = lines[index]
            value = row.strip()
            if index in fenced_rows or status_boundary(value):
                break
            if not value:
                indent = None
                continue
            if head := _CLAUDE_WARNING_START.fullmatch(row.rstrip()):
                indent, value = head.groups()
                if status_boundary(value):
                    break
            elif value.startswith("⚠"):
                break
            elif claude_footer(row):
                return warning
            elif indent is None or not row.startswith(indent):
                break
            if (rule(value) or _is_activity_glyph(value[0])
                    or value.startswith(("●", "⏵", "⏸", "←", "→"))):
                break
            warning.add(index)
        return set()

    # Only a complete composer suffix can supersede old modal text. Numbered
    # choices use the same pointer, but are not an ordinary input prompt.
    def codex_activity_footer(rows, index, prompt):
        # Keep the paired frame as evidence of a real composer and pass its
        # width to the shared footer parser. Without it, a wrapped task label
        # immediately below the lower rule is rejected as an unseparated draft.
        start = next((i for i, row in enumerate(rows) if row.strip()), len(rows))
        frame_width = codex_composer_frame_width(lines, index, fenced_rows)
        if start < len(rows) and rule(rows[start]):
            rows = rows[:start] + rows[start + 1:]
        # In a framed Codex composer the native shortcut footer alternates
        # between "? for shortcuts" and "esc to interrupt" during work.
        # Validate the whole footer using the shared parser, not a substring
        # in arbitrary output. This is display evidence, not compact readiness.
        interrupted = False
        end = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].strip()), None)
        if frame_width and end is not None and re.fullmatch(
                r"  ← for agents · esc to interrupt(?: +⚠ \d+ warnings? · f2 to view)?",
                rows[end].rstrip()):
            rows = list(rows)
            rows[end] = rows[end].replace("esc to interrupt", "? for shortcuts", 1)
            interrupted = True
        footer = codex_composer_footer(rows, prompt, frame_width=frame_width)
        return footer, bool(footer and interrupted)

    composer = None
    verified_codex = None
    codex_interrupt_footer = claude_interrupt_footer = False
    codex_warning_suffix = claude_warning_suffix = False
    for index in range(len(lines) - 1, max(-1, len(lines) - CODEX_PROMPT_ROWS - 1), -1):
        # Draft lines are indented, even when they quote a terminal prompt.
        prompt = re.fullmatch(r"[❯›»](?:\s+(.*))?", lines[index])
        if index in fenced_rows or prompt is None or _NUMBERED_OPTION_RE.match(prompt[1] or ""):
            continue
        suffix = lines[index + 1:]
        is_codex = lines[index].startswith(("›", "»"))
        if is_codex:
            verified_codex, codex_interrupt_footer = codex_activity_footer(suffix, index, prompt[1])
            if verified_codex is None:
                start = index + 1
                if not _codex_empty_prompt(prompt[1]):
                    # A draft's own warning-shaped lines are still draft.
                    # Only inspect rows beyond its original blank separator.
                    start = next((i + 1 for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
                warning = _notice_rows(lines, fenced_rows, start, _CODEX_USAGE_WARNING_RE, limit=5)
                if warning:
                    footer = [row for i, row in enumerate(suffix, index + 1) if i not in warning]
                    verified_codex, codex_interrupt_footer = codex_activity_footer(footer, index, prompt[1])
                    codex_warning_suffix = verified_codex is not None
            if verified_codex:
                composer = index
                break
            # A model-shaped rejection cannot become an activity footer via
            # the looser context-only and control-only display rules below.
            if any(_CODEX_MODEL_FOOTER_RE.match(row) for row in suffix):
                continue
        if len(lines) - index > 16:
            continue
        if not any(_STATUSLINE_HINT_RE.search(row) or clipped_status(row)
                   or usage_footer(row) or mode_footer(row)
                   or row.strip().startswith("? for shortcuts") for row in suffix):
            continue
        warning = set()
        if (not is_codex and index > 0 and index - 1 not in fenced_rows
                and rule(lines[index - 1]) and suffix and rule(suffix[0])):
            warning = claude_warnings(index + 2)
            suffix = without_claude_task_list(suffix)
        if all(i in warning or chrome(row) for i, row in enumerate(suffix, index + 1)):
            composer = index
            claude_warning_suffix = bool(warning)
            if not is_codex:
                footer = next((row.strip() for row in reversed(suffix) if row.strip()), "")
                claude_interrupt_footer = mode_footer(footer) and interrupt_control(footer)
            break
    extended_codex_footer = verified_codex is not None and verified_codex.extended
    codex_composer = (composer is not None and lines[composer].startswith(("›", "»"))
                      and (verified_codex is not None or any(
                          _CTX_CODEX_LEFT_RE.search(row) or _CTX_CODEX_USED_RE.search(row)
                          for row in lines[composer + 1:])))
    current = lines[:composer] if composer is not None else lines[:]
    while current and (not current[-1].strip() or (not extended_codex_footer and rule(current[-1]))):
        current.pop()
    if (codex_composer and composer > 0 and current
            and composer - 1 not in fenced_rows and rule(current[-1])):
        # The rule directly above a Codex prompt is the input box's top border,
        # so the work block is read from the rows above the box.
        current.pop()
        while current and not current[-1].strip():
            current.pop()
    claude_decorated = claude_warning_suffix
    if (composer is not None and composer > 0 and lines[composer].startswith("❯")
            and rule(lines[composer - 1]) and current
            and len(current) - 1 not in fenced_rows and _CLAUDE_UPDATE_NOTICE.fullmatch(current[-1])):
        claude_decorated = True
        current.pop()
        while current and not current[-1].strip():
            current.pop()

    # Only complete native queue chrome may expose the work block above it.
    queue_removed = False
    if (codex_composer and current and current[-1].rstrip() in (
            '    ⇧← edit last queued message', '    shift+← edit last queued message',
            '    ⇧← to answer', '    shift+← to answer')):
        start = len(current) - 2
        while start >= 0 and current[start].startswith('  '):
            start -= 1
        queued = current[start + 1:-1]

        def queue_item(row):
            return row.startswith('  ↳ ') and bool(row[4:].strip())

        edit_footer = current[-1].rstrip().endswith('edit last queued message')
        message_queue = (edit_footer and queued and queue_item(queued[0])
                         and all(queue_item(row) or (row.startswith('    ') and row.strip())
                                 for row in queued))
        # A deferred human question is also displayed in the native queue
        # while the current turn keeps running. Do not remove arbitrary prose.
        question_queue = (not edit_footer and len(queued) == 1
                          and re.fullmatch(r'  \? (?:1 question|[2-9][0-9]* questions|1[0-9]+ questions)',
                                           queued[0].rstrip()) is not None)
        if (start >= 0 and start not in fenced_rows
                and current[start].rstrip() == '• Queued follow-up inputs'
                and (message_queue or question_queue)):
            del current[start:]
            while current and not current[-1].strip():
                current.pop()
            queue_removed = True

    def timed_codex_work(row):
        # Preserve fixed native labels (including MCP initialization). A
        # generated label must be one complete status, not fragments of prose.
        if _CODEX_NATIVE_WORK_RE.fullmatch(row):
            return True
        match = re.fullmatch(
            rf"[{_CODEX_WORK_GLYPHS}] [^()\n·•]{{1,160}} (?P<control>\({_CODEX_WORK_CLOCK} • (?P<hint>esc to interrupt\).*))",
            row)
        if match is None:
            return False
        if _CODEX_INTERRUPT_END_RE.fullmatch(match["hint"]):
            return True
        # Clipped /ps hints require the verified current composer.
        return (verified_codex is not None
                and _codex_truncated_work(f"• Working {match['control']}") is not None)

    generic_scan_stop = max(-1, len(current) - 26)
    if codex_composer:
        # Background waits, extended footers, and wrapped warnings require a current native status block.
        scan_start = generic_scan_stop + 1
        wrapped_warning_rows = (_notice_rows(current, fenced_rows, scan_start, _CODEX_USAGE_WARNING_RE,
                                              limit=5, wrapped_only=True)
                                if verified_codex is not None else set())
        for index in range(len(current) - 1, scan_start - 1, -1):
            if index in fenced_rows:
                break
            row = current[index].rstrip()
            if not row or index in wrapped_warning_rows or _CODEX_USAGE_WARNING_RE.fullmatch(row):
                continue
            if extended_codex_footer and row.startswith("  └ Tip: "):
                continue
            if (codex_warning_suffix and row.startswith("  ") and index > scan_start
                    and index - 1 not in fenced_rows):
                glyph = current[index - 1].rstrip()
                if len(glyph) == 1 and glyph in _CODEX_WORK_GLYPHS:
                    row = f"{glyph} {row.lstrip()}"
            # A single detail row is part of the spinner directly above it.
            if row.startswith("  └ ") and index > scan_start and index - 1 not in fenced_rows:
                row = current[index - 1].rstrip()
            if verified_codex is not None and timed_codex_work(row):
                return "work", row
            if (extended_codex_footer or codex_warning_suffix or wrapped_warning_rows
                    or _CODEX_BACKGROUND_WAIT_PREFIX_RE.match(row)) and (
                _CODEX_NATIVE_WORK_RE.fullmatch(row)
                or _CODEX_BARE_WORK_RE.fullmatch(row)
                or _CODEX_BARE_BACKGROUND_WAIT_RE.fullmatch(row)
                or _codex_truncated_work(row) is not None
            ):
                return "work", row
            break
        if codex_interrupt_footer:
            return "work", ""
        if extended_codex_footer or codex_warning_suffix:
            return "wait", ""
        # The generic scan may only see work below the newest wrapped warning.
        generic_scan_stop = max(wrapped_warning_rows, default=generic_scan_stop)

    # The work marker must reach the end of this block, rather than merely
    # occur somewhere in the capture. A single exact interrupt hint remains a
    # supported minimal UI; prose mentioning that hint is not a control.
    def continuation(row):
        value = row.strip()
        if not value or (codex_composer and _CODEX_USAGE_WARNING_RE.fullmatch(row.rstrip())):
            return True
        return (row[:1].isspace()
                and value[0] not in _CODEX_WORK_GLYPHS
                and not value.startswith(("⏺", "❯", "›", "»", "```", "~~~", "Hooks need review"))
                and not (_ASK_Q_RE.match(value) or _QUESTION_RE.match(value) or _ASK_CODEX_RE.match(value))
                and not (_is_activity_glyph(value[0]) and _LAST_T_RE.search(value)))

    def claude_widget_tail(rows):
        rows = [row for row in rows if row.strip()]
        return (not rows or (len(rows) > 1 and rows[0].startswith("  ")
                            and rows[0].strip() == "Current tasks"
                            and all(row.startswith("    ") and not _activity_boundary(row.strip())
                                    for row in rows[1:])))

    # Retain the existing 25-line task-widget window. Only indented widget
    # continuations may follow a live work label; replies and later controls
    # end that block. The label itself still has at most two wrapped lines.
    for start in range(len(current) - 1, generic_scan_stop, -1):
        block = current[start:]
        # Background waits above a Codex composer were checked with the native block.
        if codex_composer and _CODEX_BACKGROUND_WAIT_PREFIX_RE.match(block[0]):
            continue
        if start in fenced_rows or not block[0].strip() or not all(continuation(row) for row in block[1:]):
            continue
        # Codex puts its work indicator at column zero. Indented copies may
        # appear in output immediately above a composer or queue.
        if block[0][0].isspace() and (
                queue_removed or (codex_composer and block[0].lstrip()[0] in _CODEX_WORK_GLYPHS)):
            continue
        for width in range(1, min(3, len(block)) + 1):
            label = block[:width]
            if any(not row.strip() for row in label):
                continue
            candidate = "\n".join(row.strip() for row in label)
            if claude_decorated:
                if not claude_widget_tail(block[width:]):
                    continue
                if any("…" in row for row in label[:-1]):
                    # A spinner can wrap its elapsed/token counters. Other
                    # prose following its completed label is a boundary.
                    joined = " ".join(row.strip() for row in label)
                    if not _claude_wrapped_progress(joined):
                        continue
                    candidate = joined
            if candidate == "esc to interrupt" and not claude_decorated:
                return "work", candidate
            codex_glyph = candidate[0] in _CODEX_WORK_GLYPHS
            if not (_is_activity_glyph(candidate[0]) or codex_glyph):
                continue
            # Codex uses the same timed interrupt UI for MCP initialization.
            # It may append the exact background-terminal summary after the
            # hint; nothing else may follow it.
            if codex_glyph and (width == 1 or queue_removed):
                if queue_removed:
                    # Match the entire wrapped status exposed by an admitted queue,
                    # not an exact-looking prefix followed by old output.
                    wrapped_detail = (1 < width == len(block) - 1
                                      and len(current) - 1 not in fenced_rows
                                      and block[-1].rstrip().startswith("  └ "))
                    if width != len(block) and not wrapped_detail:
                        continue
                    candidate = " ".join(row.strip() for row in label)
                if timed_codex_work(candidate):
                    return "work", candidate
                if codex_composer and (
                    _CODEX_BARE_WORK_RE.fullmatch(candidate)
                    or _codex_truncated_work(candidate) is not None
                ):
                    return "work", candidate
                if queue_removed:
                    continue
            if width > 1 and len(label[0].strip()) == 1:
                candidate = label[0].strip() + " " + " ".join(row.strip() for row in label[1:])
            match = _WORK_CODEX_RE.match(candidate) or _WORK_CLAUDE_TASK_RE.match(candidate)
            if match and "\n" not in candidate[match.end():].rstrip():
                return "work", "\n".join(label)
    if composer is not None:
        # Between spinner renders the interrupt control is the only evidence.
        # Prefer the main spinner above for timing, never a child task's clock.
        if claude_interrupt_footer:
            return "work", ""
        return "wait", ""

    return current_modal_activity(current) or unknown, ""


def _parse_runtime(text: str, *, current_activity=None) -> dict:
    """ペイン文字列 → runtime 値。現在の操作領域から動作状態を読む。"""
    m = _CTX_RE.search(text)
    if m:                                   # Claude: "ctx: N% used"
        ctx_used = int(m.group(1))
    else:                                   # Codex: "Context N% left|used"
        cl = _CTX_CODEX_LEFT_RE.search(text)
        cu = _CTX_CODEX_USED_RE.search(text)
        if cl:
            ctx_used = 100 - int(cl.group(1))
        elif cu:
            ctx_used = int(cu.group(1))
        else:
            ctx_used = None
    # 既存の完全な ``(1M context)`` は従来どおり全 capture から採り、
    # Model 行の新書式・幅切れだけは誤読を避けるため末尾10行に限定する。
    tail_for_model = "\n".join(text.splitlines()[-10:])
    w = (
        _WIN_RE.search(text)
        or _WIN_MODEL_RE.search(tail_for_model)
        or _WIN_TRUNC_RE.search(tail_for_model)
    )
    ctx_window = re.sub(r"\s+", "", w.group(1)).upper() if w else None
    model_rows = _model_screen_rows(text)
    card_model, card_effort = codex_model_effort(text)
    pane_model = card_model.replace(" ", "-") if card_model else _pane_model_from(model_rows)
    act, work_block = current_activity or _runtime_activity(text)
    act = act or "wait"
    work_secs = work_disp = last_disp = None
    if act == "work":
        t = _ACTIVE_T_RE.search(work_block) or _CODEX_BARE_BACKGROUND_WAIT_RE.fullmatch(work_block)
        if t is None and "\n" in work_block:
            t = _claude_wrapped_progress(" ".join(work_block.split()))
        if t:
            work_secs, work_disp = _dur(
                int(t.group(1) or 0), int(t.group(2) or 0), int(t.group(3)))
        else:
            truncated = _codex_truncated_work(work_block)
            if truncated is not None:
                work_secs, work_disp = truncated
    else:
        # 直前ターンの所要（最後にマッチしたもの＝最新）
        ms = _LAST_T_RE.findall(text)
        if ms:
            h, m, s = ms[-1]
            _, last_disp = _dur(int(h or 0), int(m or 0), int(s))
    result = {"ctx_used": ctx_used, "act_state": act,
              "ctx_window": ctx_window, "work_secs": work_secs,
              "work_disp": work_disp, "last_disp": last_disp, "pane_model": pane_model}
    phase = reader_compaction(text, ("claude", "codex", "antigravity"))
    if phase:
        result["_reader_compaction"] = phase
    if card_model:
        result.update(codex_card_model=card_model, codex_card_effort=card_effort)
    return result


def _runtime_generation(created: int | None, session_id: str | None) -> str:
    """tmux server 内で session を一意にする generation token。"""
    return f"{int(created or 0)}:{session_id or ''}"


def _prune_runtime_cache(sessions: dict[str, dict]) -> None:
    """終了または同名で再作成された tmux session の runtime を破棄する。"""
    generations = {
        name: _runtime_generation(
            record.get("created"), record.get("session_id")
        )
        for name, record in sessions.items()
    }
    with _rt_lock:
        for name, (_, generation, _) in list(_rt_cache.items()):
            if generations.get(name) != generation:
                _rt_cache.pop(name, None)
                _provider_captures.pop(name, None)
        for name, (_, (_, generation), _) in list(_NATIVE_CONTEXT_CACHE.items()):
            if generations.get(name) != generation:
                _NATIVE_CONTEXT_CACHE.pop(name, None)
        for name, (generation, _, _) in list(_human_wait_captures.items()):
            if generations.get(name) != generation:
                _human_wait_captures.pop(name, None)


_NATIVE_CONTEXT_CACHE = {}
_READ_RUNTIME_PANE = object()


def _runtime_capture_suffix(program):
    # Native activity is based on the viewport. dsh needs the styles that
    # identify a clipped approval panel.
    if program in harness_runtime.HARNESSES:
        return ('-e',) if program == 'dsh' else ()
    return ('-S', '-45')


def _roster_tmux_observations(sessions, classifications):
    captures, variables = {}, {}
    now = time.monotonic()
    with _rt_lock:
        for name, (program, _, running, _) in classifications.items():
            session = sessions[name]
            if not _valid(name) or not (session.get("server_pid") and session.get("pane_pid")):
                continue
            if agent_card.HARNESS_KIND.get(program) and agent_card.parent_name(session.get("parent_agent"), name):
                variables[name] = ("PARENT_AGENT",)
            if not running:
                continue
            generation = _runtime_generation(session.get("created"), session.get("session_id"))
            cache = _rt_cache
            if program in harness_runtime.HARNESSES:
                cache, generation = _NATIVE_CONTEXT_CACHE, (program, generation)
            hit = cache.get(name)
            if _fresh_roster_observation() or not hit or hit[1] != generation or now - hit[0] >= _RT_TTL:
                captures[name] = ('-J', *_runtime_capture_suffix(program))
    if captures or variables:
        try:
            batch = getattr(_legacy_tmux_consumer(), "dashboard_observations", None)
            if batch is not None:
                return batch(sessions, captures, variables)
        except (OSError, RuntimeError, subprocess.SubprocessError):
            # Missing or unproven batch observations use normal target admission.
            pass
    return {}, {}


def _roster_runtime(name, session, program, screens):
    args = (name, session.get("created"), session.get("session_id"))
    captured = {"screen": screens[name]} if name in screens else {}
    if program in harness_runtime.HARNESSES:
        return _native_context_runtime(*args, program, **captured)
    runtime = _agent_runtime(*args, **captured)
    # Mail and the roster share a pane capture. Keep the cached activity
    # program-independent and apply only this harness's choice on read.
    native = human_wait.PROGRAMS.get(program)
    with _rt_lock:
        observed = _human_wait_captures.get(name)
        evidence = (observed[2].get(native)
                    if observed and observed[0] == _runtime_generation(*args[1:]) else None)
    if human_wait.choice_wait(evidence):
        return {**runtime, "act_state": "ask"}
    idle_composer = runtime.get("act_state") == "wait" and evidence == "clear"
    if (native == "agy" and runtime.get("act_state") not in {"ask", "question"}
            and not idle_composer and _agy_confirmation_pending(name, session)):
        return {**runtime, "act_state": "ask"}
    return runtime


def _capture_pane(args, *, timeout):
    """A pane can disappear between the session snapshot and capture."""
    try:
        result = _tmux_run(['capture-pane', *args], capture_output=True, text=True, timeout=timeout)
    except RuntimeError as exc:
        if str(exc) != "TMUX_TARGET_UNAVAILABLE":
            raise
        return None
    return result.stdout if result.returncode == 0 else None


def _runtime_screen(target, program=None):
    return _capture_pane(['-p', '-J', '-t', target, *_runtime_capture_suffix(program)], timeout=3)


def _dsh_superseded_model(session):
    """dsh's status line names the model its log recorded at launch, so after a change it lags one launch."""
    state = _card_private_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{session}.json")
    launch = _card_private_mapping(Path(state.get("harness_state_dir") or os.devnull) / "input.json")
    return (launch.get("model_switch") or {}).get("from")


def _native_context_runtime(session, created, session_id, program, *, screen=_READ_RUNTIME_PANE):
    """Capture current context and activity, retaining only a verified model within its generation."""
    generation = (program, _runtime_generation(created, session_id))
    now = time.monotonic()
    with _rt_lock:
        cached = _NATIVE_CONTEXT_CACHE.get(session)
        if (not _fresh_roster_observation() and cached and cached[1] == generation
                and now - cached[0] < _RT_TTL):
            return cached[2]
    result = {'ctx_used': None, 'ctx_window': None, 'act_state': None}
    evidence = None
    if _valid(session):
        try:
            # A pane target needs the colon after an exact session selector.
            if screen is _READ_RUNTIME_PANE:
                screen = _runtime_screen(f'={session}:', program)
            if screen is not None:
                result = harness_context.parse_context(screen, program)
                model = harness_context.parse_model(_model_screen_rows(screen), program)
                if model and not (program == 'dsh' and model == _dsh_superseded_model(session)):
                    result['pane_model'] = model
                result['act_state'], elapsed = harness_activity.observe_activity(screen, program)
                if elapsed is not None:
                    result['work_secs'], result['work_disp'] = _dur(*elapsed)
                evidence = human_wait.observe(screen, program, result['act_state'])
                if human_wait.choice_wait(evidence):
                    result['act_state'] = 'ask'
                phase = reader_compaction(screen, (program,))
                if phase:
                    result["_reader_compaction"] = phase
                if program == 'dsh':
                    result['dsh_card_effort'] = harness_context.dsh_effort(screen)
        except (OSError, subprocess.SubprocessError):
            pass
    with _rt_lock:
        previous = _NATIVE_CONTEXT_CACHE.get(session)
        if previous and previous[0] > now:
            return previous[2] if previous[1] == generation else result
        if (created and session_id and previous and previous[1] == generation
                and not result.get('pane_model') and previous[2].get('pane_model')):
            result['pane_model'] = previous[2]['pane_model']
        if len(_NATIVE_CONTEXT_CACHE) > 512:
            _NATIVE_CONTEXT_CACHE.clear()
        _NATIVE_CONTEXT_CACHE[session] = (now, generation, result)
        _human_wait_captures[session] = (generation[1], now, {program: evidence})
    return result


def _agent_runtime(
    session: str,
    session_created: int | None,
    session_id: str | None = None,
    *, screen=_READ_RUNTIME_PANE,
) -> dict:
    """running session の runtime。属性だけを generation 内で保持する。"""
    now = time.monotonic()
    generation = _runtime_generation(session_created, session_id)
    with _rt_lock:
        hit = _rt_cache.get(session)
        if hit and hit[1] != generation:
            _rt_cache.pop(session, None)
            hit = None
        if hit and not _fresh_roster_observation() and (now - hit[0]) < _RT_TTL:
            return hit[2]
    out = {"ctx_used": None, "act_state": None, "ctx_window": None,
           "work_secs": None, "work_disp": None, "last_disp": None,
           "pane_model": None}
    observed = {}
    if _valid(session):
        try:
            if screen is _READ_RUNTIME_PANE:
                screen = _runtime_screen(session)
            if screen is not None:
                current = _runtime_activity(screen, unknown=None)
                out = _parse_runtime(screen, current_activity=current)
                observed = {program: human_wait.observe(screen, program, current[0])
                            for program in ("codex", "claude", "agy")}
                with _rt_lock:
                    _provider_captures[session] = (generation, now, provider_stalls.observe(screen))
            else:
                with _rt_lock:
                    _provider_captures[session] = (generation, now, {"state": "unknown"})
        except Exception:
            with _rt_lock:
                _provider_captures[session] = (generation, now, {"state": "unknown"})
    with _rt_lock:
        previous = _rt_cache.get(session)
        if previous and previous[1] == generation:
            for key in _RT_STICKY_KEYS:
                if not out.get(key):
                    out[key] = previous[2].get(key)
        _rt_cache[session] = (now, generation, out)
        _human_wait_captures[session] = (generation, now, observed)
    return out


def term_capture(session: str, lines: int) -> dict:
    """tmux ペインを ANSI 付き(-e)でキャプチャ。読み取り専用。

    capture-pane -e は SGR(色)のみ出力しカーソル制御は含まないため、
    フロントは SGR パーサだけで安全に描画できる。"""
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    if not _has_session(session):
        return {"ok": False, "error": f"session '{session}' は存在しません"}
    lines = max(40, min(4000, lines))
    # capture-pane の -t はペイン指定。= 接頭辞は不可なのでセッション名を
    # そのまま渡す(存在は上で has-session -t =session で厳密確認済み)。
    content = _capture_pane(['-e', '-p', '-J', '-t', session, '-S', f'-{lines}'], timeout=6)
    if content is None:
        return {"ok": False, "error": "capture-pane 失敗"}
    return {"ok": True, "session": session, "content": content}


_TOOLS_UNSET = object()
_PERMISSION_HISTORY_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,255}")
_PERMISSION_SETTINGS_MISSING = "No saved launch settings; use Resume"
_PERMISSION_UNSUPPORTED = "This harness cannot change permissions on resume"
_PERMISSION_HISTORY_UNVERIFIED = "The agent's conversation or launch could not be verified"


def _uses_claude_channels(pane_pid, process_tree):
    pid = _agent_process_pid(
        pane_pid, process_tree, "claude",
        match=lambda pid, _name, _program: agent_process.claude_channels(agent_process.argv(pid)),
    )
    return pid is not None


def _permission_resident_reason(session, *, persistent, channels=False):
    # Site-managed residents can outlive the process used to identify their launcher.
    if channels:
        return "Changing permissions would disconnect Claude Channels"
    if persistent:
        return "Persistent agents cannot change permissions on resume"
    if session in (name.strip() for name in _env_text("AGENTSTACK_PERMISSION_RESIDENT_AGENTS").split(",")):
        return "This operator-managed resident cannot change permissions on resume"
    return ""


def _standalone_permission_block(registration, name):
    runtime = Path(RUNTIME_DIR)
    tombstone = runtime / "child-resume-tombstones" / f"{registration['agent_id']}.json"
    if os.path.lexists(tombstone):
        retired = _card_private_mapping(tombstone)
        if (retired.get("agent_id") == registration["agent_id"] and retired.get("agent_name") == name
                and retired.get("project_key") == registration["project_key"]):
            if retired.get("reason") == "retention_expired":
                return "Saved resume settings have expired"
            if retired.get("reason") == "purged":
                return "Saved resume settings were purged"
        return "A prior managed launch requires its saved resume settings"
    try:
        token = (runtime / f"agent_token_{name}").lstat()
    except OSError:
        return "The standalone owner credential is unavailable"
    if not stat.S_ISREG(token.st_mode) or token.st_uid != os.getuid() or token.st_mode & 0o077:
        return "The standalone owner credential is unsafe"
    return ""


# Trusted local clients confirm widening. The one-use review ties the stopped
# resume to the live preflight, even after the original tmux pane is gone.
_APPROVAL_REVIEWS = {}
_APPROVAL_LOCK = threading.Lock()


def _approval_review(session, state, document, permission, check_only):
    mode = permission["approval_mode"]
    previous = permission["previous_approval"]
    target = (session, state["agent_id"], state["project_key"], state["program"],
              state["harness_state_dir"], document.get("resume_attempt_at"),
              document["cwd"], permission["history_session_id"], previous, mode)
    with _APPROVAL_LOCK:
        now = time.monotonic()
        for key, (expires, _) in list(_APPROVAL_REVIEWS.items()):
            if expires <= now:
                del _APPROVAL_REVIEWS[key]
        if not check_only:
            if _APPROVAL_REVIEWS.pop(permission.get("review"), (0, None))[1] != target:
                raise ValueError("Approval review expired or the session changed")
            return {}
        ticket = secrets.token_hex(32)
        if len(_APPROVAL_REVIEWS) >= 64:
            del _APPROVAL_REVIEWS[next(iter(_APPROVAL_REVIEWS))]
        _APPROVAL_REVIEWS[ticket] = (time.monotonic() + 90, target)
        return {"review": ticket}


def _valid_permission_request(permission):
    """Validate the requested changes independently of the session's harness."""
    if not isinstance(permission, dict):
        return False
    if "adopt" in permission and permission["adopt"] is not True:
        return False
    if "approval_mode" in permission:
        sid = permission.get("history_session_id")
        target = permission["approval_mode"]
        widening = target == "danger-full-access" or (
            target == "auto-review" and permission.get("previous_approval") == "workspace-write")
        return (set(permission) - {"review", "confirmed"} == {"history_session_id", "approval_mode", "previous_approval"}
                and (permission.get("confirmed") is True if widening else "confirmed" not in permission)
                and isinstance(sid, str) and _PERMISSION_HISTORY_ID.fullmatch(sid) is not None
                and permission["approval_mode"] in ("workspace-write", "auto-review", "danger-full-access")
                and permission["previous_approval"] in ("workspace-write", "danger-full-access", "auto-review")
                and permission["approval_mode"] != permission["previous_approval"]
                and ("review" not in permission or isinstance(permission["review"], str)
                     and re.fullmatch("[0-9a-f]{64}", permission["review"]) is not None))
    ego_fields = {"browser_auth", "browser_profile"} & permission.keys()
    if ego_fields:
        if permission.get("browser_mode") != "ego":
            return False
        try:
            _child_tools_module().normalize_selection(tools={
                "browser_mode": "ego", **{key: permission[key] for key in ego_fields}})
        except ValueError:
            return False
    fields = set(permission) - {"history_session_id", "adopt", "personal_browser"} - ego_fields
    if fields not in ({"computer_use"}, {"browser_mode"}, {"browser_use"}, {"computer_use", "browser_mode"}):
        return False
    sid = permission.get("history_session_id")
    return (isinstance(sid, str) and _PERMISSION_HISTORY_ID.fullmatch(sid) is not None
            and ("computer_use" not in fields or permission["computer_use"] in ("off", "view", "control"))
            and ("browser_mode" not in fields or permission["browser_mode"] in agent_card.BROWSER_MODES)
            and ("personal_browser" not in permission or (
                permission.get("browser_mode") == "personal" and _valid_personal_browser(permission["personal_browser"])))
            and ("browser_use" not in fields or type(permission["browser_use"]) is bool))


def _standalone_permission_state(registration, provider, sid, cwd, *, live=None, **profile):
    """Build a retained record for the verified owner of a direct launch."""
    if not cwd or not Path(cwd).is_absolute() or not Path(cwd).is_dir():
        raise ValueError("The original working directory is unavailable")
    if live:
        name = registration["agent_name"]
        candidate = live.get("parent_agent")
        if candidate or _tmux_session_env(name, "PARENT_AGENT"):
            raise ValueError("Only a parentless direct launch can move to managed permissions")
    runtime = Path(RUNTIME_DIR)
    name = registration["agent_name"]
    module = _child_resume_module()
    state_path = module._paths(runtime, name)[0]
    if os.path.lexists(state_path):
        raise ValueError("A prior managed launch requires its saved resume settings")
    reason = _standalone_permission_block(registration, name)
    if reason:
        raise ValueError(reason)
    credential = module._read_private(runtime / f"agent_token_{name}", "standalone owner credential",
                                      module.MAX_TOKEN_BYTES).decode("utf-8").strip()
    if not credential:
        raise ValueError("The verified standalone owner credential is empty")
    now = datetime.now(timezone.utc)
    retention_days = int(_env_text("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30"))
    if retention_days <= 0:
        raise ValueError("Managed resume retention is disabled")
    return {**{key: registration[key] for key in ("agent_id", "agent_name", "project_key", "program")},
            "schema_version": module.SCHEMA_VERSION, "launch_origin": "child", "provider": provider,
            "registration_token": credential, "permission_adoption": sid,
            "retired_at": module._timestamp(now),
            "resume_expires_at": module._timestamp(now + timedelta(days=retention_days)), **profile}


def _permission_resume_material(session, sid, *, live=None):
    """One identity and launch check shared by preflight, guarded exit and jump."""
    if not isinstance(sid, str) or not _PERMISSION_HISTORY_ID.fullmatch(sid):
        raise ValueError("A valid history_session_id is required")
    if session.startswith(("warm-", "pending-")):
        raise ValueError("Warmup and pending sessions cannot change permissions")
    profile = _persistent_profile_display(_persistent_profiles().get(session, []))
    reason = _permission_resident_reason(session, persistent=bool(profile))
    if reason:
        raise ValueError(reason)
    if live:
        if not (re.fullmatch(r"\$\d+", live.get("session_id", "")) and live.get("created", 0) > 0):
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        if live.get("mail_disabled") == "1":
            raise ValueError("Conversation-only resume has no saved permissions")
    program = _agent_program(session)
    if (live and live.get("pane_pid") and program in {"claude", "claude-code"}
            and _uses_claude_channels(live["pane_pid"], _process_tree_snapshot(fresh=True))):
        raise ValueError(_permission_resident_reason(session, persistent=False, channels=True))
    runtime = pathlib.Path(RUNTIME_DIR)
    directory = runtime / "child-agents"
    module = _child_resume_module()
    if program == "antigravity":
        if not (sys.platform == "darwin" or _is_wsl()):
            raise ValueError("Managed Antigravity permissions require macOS or WSL")
        if not os.path.lexists(directory / f"{session}.json"):
            registration = _resume_registration(session, {"antigravity"})
            if registration is None or registration["program"] != program:
                raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
            cwd = agy_history.resume_workspace(runtime, session, registration, sid, session=live)
            binary = shutil.which(os.environ.get("AGENTSTACK_GEMINI_BIN") or "agy")
            if not binary:
                raise ValueError("The Antigravity CLI is unavailable")
            info = cwd.stat()
            plan = {"cwd": str(cwd), "workspace_file_id": [info.st_dev, info.st_ino],
                    "binary": os.path.abspath(binary), "python": sys.executable,
                    "model": registration.get("model") or None, "tools": [], "standalone": True}
            state = _standalone_permission_state(registration, program, sid, str(cwd), live=live,
                                                 gemini_launch=plan)
            return program, program, state, module.tools_record_path(runtime, session), {
                "base": "default", "tools": {}}, str(cwd)
        _registration, state, helper, cwd, actual_sid = _gemini_resume_material(session, live=live)
        if actual_sid != sid:
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        agy = _gemini_interactive_module(str(helper))
        changed = agy["permission_selection"](runtime, state, sid)
        spec = changed["selection"] if changed else agy["_tool_selection"](state["gemini_launch"])
        return program, program, state, module.tools_record_path(runtime, session), spec, str(cwd)
    if program in harness_runtime.HARNESSES:
        registration, state, document = _native_resume_material(session, program, allow_active=bool(live))
        history = _dsh_history_binding if program == "dsh" else _hermes_history_binding
        binding = history(session, session_created=live["created"] if live else None)
        if (document["resume_session_id"] != sid or binding.get("history_binding") != "bound"
                or binding.get("history_session_id") != sid):
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        parent = state.get("parent_agent")
        live_parent = _card_session_env(session, live, "PARENT_AGENT", live.get("parent_agent")) if live else None
        if document.get("parent_agent", parent) != parent or (live_parent and live_parent != parent):
            raise ValueError("The agent's parent changed")
        record = module.tools_record_path(runtime, session)
        spec = module.native_tools_selection(runtime, state, document)
        return program, program, state, record, spec, document["cwd"]
    if program in _CODEX_PROGRAMS:
        registration = _codex_registration(session)
        path = _codex_transcript_path(session)
        actual_sid, cwd = _codex_meta(path) if path else (None, None)
        if registration is None or not path or actual_sid != sid:
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        if live:
            provenance = _card_codex_provenance({"name": session, "transcript_path": path}, live, registration)
        else:
            provenance, error = _codex_resume_provenance(session, registration=registration, transcript_path=path)
            if error:
                raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        record = module.tools_record_path(runtime, session)
        if (provenance or {}).get("launch_origin") == "standalone":
            state = _standalone_permission_state(registration, "codex", sid, cwd, live=live,
                                                 codex_mcp_profile="inherit", codex_standalone=True)
            return program, "codex", state, record, {"base": "default", "tools": {}}, cwd
        if (provenance or {}).get("launch_origin") != "child":
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        provider = "codex"
    elif program in {"claude", "claude-code"}:
        registration = _claude_registration(session)
        binding = _claude_history_binding(session, session_created=live["created"] if live else None)
        if (registration is None or binding.get("history_binding") != "bound"
                or binding.get("history_session_id") != sid):
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        if live and not binding.get("history_receipt_ts"):
            raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
        cwd = _transcript_cwd(binding["transcript_path"])
        policy = _claude_chrome_policy_module()
        record = pathlib.Path(policy.session_path(str(directory), session, sid))
        saved = policy.session_record(str(directory), session,
                                      _claude_launch_sid(session, sid, binding["transcript_path"]))
        provider = "claude"
        if ((saved is None or saved.get("standalone") is True)
                and not os.path.lexists(directory / f"{session}.json")):
            state = _standalone_permission_state(registration, provider, sid, cwd, live=live)
            default = {"base": "default", "tools": {}, "standalone": True, "claude_chrome": False, "chrome_device": ""}
            return program, provider, state, record, saved or default, cwd
    else:
        raise ValueError(_PERMISSION_UNSUPPORTED)
    if registration["program"] != program:
        raise ValueError(_PERMISSION_HISTORY_UNVERIFIED)
    if not os.path.lexists(directory / f"{session}.json"):
        raise ValueError(_PERMISSION_SETTINGS_MISSING)
    if not cwd:
        raise ValueError("The original working directory is unavailable")
    state = module.inspect_retained(
        runtime, session, agent_id=registration["agent_id"],
        project_key=registration["project_key"], program=registration["program"],
        allow_active=bool(live),
    )
    if provider == "codex":
        saved = _codex_saved_permission_tools(directory, session, state)
    elif saved is None:
        saved = _claude_live_default_tools(live, state)
    if saved is None:
        raise ValueError(_PERMISSION_SETTINGS_MISSING)
    standalone = (saved["standalone"] if provider == "claude"
                  else state.get("codex_standalone") is True)
    if live:
        live_parent = _card_session_env(session, live, "PARENT_AGENT", live.get("parent_agent"))
        if live_parent and live_parent != state.get("parent_agent"):
            raise ValueError("The agent's parent changed")
    if standalone and state.get("parent_agent"):
        raise ValueError("The saved standalone launch has a parent")
    if (live and standalone and provider == "claude"
            and _tmux_session_env(session, "AGENTSTACK_CLAUDE_LAUNCH_ID") != saved["launch_id"]):
        if not (saved["launch_id"].startswith(_CLAUDE_DEFAULT_LAUNCH)
                and _claude_live_default_tools(live, state) is not None):
            raise ValueError(_PERMISSION_SETTINGS_MISSING)
    if provider == "claude" and not live and _claude_conversation_reason(session)[1]:
        raise ValueError("Conversation-only resume has no saved permissions")
    return program, provider, state, record, saved, cwd



def _valid_resume_expected(proof):
    if not isinstance(proof, dict) or set(proof) != {
        "program", "category", "history_session_id", "session_action_revision",
    }:
        return False
    program, history = proof["program"], proof["history_session_id"]
    if not isinstance(program, str) or not isinstance(history, str) or not 0 < len(history) <= 256 or not history.strip():
        return False
    revision = proof["session_action_revision"]
    if proof["category"] == "finished":
        return isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{64}", revision) is not None
    return proof["category"] in ("gone", "retired") and revision is None


def _resume_target_changed():
    return {"ok": False, "error": "The stopped conversation or terminal changed. Review Resume again"}


def _confirmed_resume_options(session, proof):
    """Re-read the binding without roster caches, and keep the exact tmux husk if present."""
    sessions = tmux_state()
    row = lookup_agent(session, sessions=sessions)
    if (not row or row.get("running") is not False
            or any(row.get(key) != proof[key] for key in ("program", "category"))):
        return None
    binding = _history_binding_fields(row, now=time.time(), session_state=sessions.get(session))
    if binding.get("history_binding") != "bound" or binding.get("history_session_id") != proof["history_session_id"]:
        return None
    revision = proof["session_action_revision"]
    sessions = tmux_state()
    if not _expected_action_launch(session, revision or "stopped", proof["program"], allow_stopped=True, sessions=sessions):
        return None
    if revision is None:
        return {"confirmed_resume": proof}
    husk = sessions.get(session)
    if husk is None:
        return None
    exact_husk = f"{husk['session_id']}|{husk['created']}|{husk['server_pid']}"
    return {"confirmed_resume": proof, "confirmed_husk": exact_husk}


_EFFORT_TOKEN = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")


def _write_private_json(target: str, payload: dict) -> None:
    temporary = target + ".tmp"
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(temporary, target)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _write_effort_state(directory: str, value, revision: int) -> dict:
    """Write pending first, then the override; a half-written pair is rolled back."""
    payload = {"value": value, "revision": revision,
               "updated_at": datetime.now(timezone.utc).isoformat(),
               "at": time.time()}
    pending = os.path.join(directory, "effort-pending.json")
    effort = os.path.join(directory, "effort.json")
    try:
        previous = Path(pending).read_bytes()
    except OSError:
        previous = None
    _write_private_json(pending, payload)
    try:
        _write_private_json(effort, payload)
    except OSError:
        try:
            if previous is None:
                os.unlink(pending)
            else:
                _write_private_json(pending, json.loads(previous))
        except (OSError, ValueError):
            pass
        raise
    return payload


_LIVE_EFFORT_HARNESSES = {
    "claude": "claude", "claude-code": "claude",
    "codex": "codex", "codex-cli": "codex",
    "antigravity": "antigravity", "dsh": "dsh", "hermes": "hermes",
}


def _live_effort_levels(kind, model=None):
    """The levels the harness catalog already advertises for this harness."""
    if kind == "claude":
        levels, _default = claude_models_mod.effort_policy(model or "")
        return tuple(levels or claude_models_mod.EFFORT_LEVELS)
    if kind == "codex":
        try:
            catalog = codex_models.resolve_catalog(launcher=codex_models.LauncherPolicy())
            policy = catalog.efforts.get(model or "")
            if policy and policy.supported:
                return tuple(policy.supported)
        except Exception:
            pass
        policy = codex_models.BUNDLED_EFFORTS.get(model or "")
        return tuple(policy.supported if policy else
                     ("low", "medium", "high", "xhigh", "max", "ultra"))
    if kind == "antigravity":
        gemini_mod = sys.modules.get("_orrery_provider_dashboard_gemini")
        if gemini_mod is None:
            try:
                if __package__:
                    from . import gemini_provider_runtime as gemini_mod
                else:
                    import gemini_provider_runtime as gemini_mod
            except Exception:
                gemini_mod = None
        if gemini_mod is not None and hasattr(gemini_mod, "model_efforts_for"):
            try:
                return tuple(gemini_mod.model_efforts_for(model or None))
            except Exception:
                pass
        # gemini_provider_runtime._EFFORTS, kept here as the public catalog order.
        return ("low", "medium", "high", "xhigh")
    return ()


def _live_effort_command(kind, value):
    if kind == "codex":
        return f"/model --reasoning={value}"
    return f"/reasoning {value}" if kind == "hermes" else f"/effort {value}"


def _native_effort_card(launch, state, effort, running):
    live = running is True
    levels, default = _native_effort_levels(launch, live=live)
    fields = {}
    if levels is not None:
        fields.update(efforts=levels, effort_default=default)
    if live and len(levels or ()) < 2:
        fields["effort_unavailable"] = "unreported" if levels is None else "unsupported"
    evidence = _effort_evidence(state) if launch["program"] == "dsh" else {}
    if (evidence.get("kind") and (not live or evidence["value"] is None
            or evidence["value"] in (levels or ()))):
        if evidence["value"] is not None:
            effort = evidence["value"]
        else:
            # A reset clears the dashboard override; the current level falls
            # back to dsh's own /effort preference, then the launch/default.
            effort = None
        fields.update(effort_source=evidence["kind"], effort_sent_at=evidence["at"])
    if launch["program"] == "dsh" and levels:
        if effort not in levels:
            # dsh does not always print its effort in the footer. Prefer the
            # footer, then the TUI's persisted /effort file, then the launch
            # input, then the catalog/default high. Never invent a level
            # outside the slider.
            tui_effort = _dsh_tui_effort(state)
            for candidate, source in (
                    (effort, "observed"),
                    (tui_effort, "observed"),
                    (launch.get("effort"), "config"),
                    (default, "default"),
                    ("high" if "high" in levels else None, "default")):
                if candidate in levels:
                    effort = candidate
                    fields["effort_source"] = source
                    break
            else:
                effort = None
        if effort in levels and not fields.get("effort_source"):
            fields["effort_source"] = "observed"
    elif levels:
        fields["effort_source"] = "observed" if effort else "config"
    if (live and len(levels or ()) > 1
            and (launch["program"] == "hermes" or evidence.get("live"))):
        fields["effort_live"] = True
    return effort, fields


def _apply_live_effort_text(session, kind, program, value, expected):
    """Type the harness's own effort command into the launch the user saw."""
    if not _expected_action_launch(session, expected, program):
        return {"ok": False, "error": "The agent changed. Refresh to continue"}
    sessions = tmux_state()
    live = sessions.get(session)
    if not live or not re.fullmatch(r"\$\d+", live.get("session_id", "")):
        return {"ok": False, "error_code": "effort_not_live",
                "error": "Only a running agent can change effort"}
    target_format = "#{session_name}|#{session_created}|#{pid}|#{pane_id}"
    selector = live["session_id"]

    def observed_target():
        return _tmux(["display-message", "-t", selector, "-p", target_format]).strip()

    observed = observed_target()
    fields = observed.split("|")
    if (len(fields) != 4 or fields[0] != session or not fields[1].isdigit()
            or not fields[2].isdigit() or not re.fullmatch(r"%\d+", fields[3])
            or fields[1:3] != [str(live["created"]), str(live["server_pid"])]):
        return {"ok": False, "error": "The agent's tmux session changed before the change"}
    pane = fields[3]

    def admit():
        return observed_target() == observed and _expected_action_launch(session, expected, program)

    error = _runtime_tmux_api()['submit_terminal_text'](
        lambda *args, **kwargs: _tmux_run(list(args), timeout=3, capture_output=True, text=True, **kwargs),
        admit, pane, _live_effort_command(kind, value),
        activity=lambda screen: harness_activity.parse_activity(screen, program))
    if error:
        return {"ok": False, "error": error, "error_code": "effort_not_live"}
    return {"ok": True, "session": session, "action": "effort",
            "pending": True, "reset": False, "value": value}


def apply_effort_change(session: str, value, expected=None) -> dict:
    """Change a running agent's next-request effort; never restarts it."""
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    if value is not None and (not isinstance(value, str) or not _EFFORT_TOKEN.fullmatch(value)):
        return {"ok": False, "error": "invalid effort value"}
    if not _has_session(session):
        return {"ok": False, "error_code": "effort_not_live",
                "error": "Only a running agent can change effort"}
    row = lookup_agent(session)
    if not row:
        return {"ok": False, "error": "agent not found", "error_code": "effort_not_live"}
    program = row.get("program") or ""
    kind = _LIVE_EFFORT_HARNESSES.get(program)
    if row.get("running") is not True or kind is None:
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This harness applies effort at launch"}
    if kind in harness_runtime.HARNESSES:
        if kind == "dsh":
            try:
                with _child_resume_module().tools_change_lock(Path(RUNTIME_DIR), session):
                    return _apply_native_effort(session, kind, value, expected)
            except (OSError, ValueError):
                return {"ok": False, "error": "Could not save the effort change"}
        return _apply_native_effort(session, kind, value, expected)
    declared = row.get("efforts")
    levels = (tuple(level for level in declared if isinstance(level, str))
              if isinstance(declared, list) and declared
              else _live_effort_levels(kind, row.get("model")))
    if value is None:
        return {"ok": False, "error_code": "effort_not_declared",
                "error": "Choose a specific effort level"}
    if value not in levels:
        return {"ok": False, "error_code": "effort_not_declared",
                "error": "effort not supported for model"}
    return _apply_live_effort_text(session, kind, program, value, expected)


def _apply_native_effort(session, kind, value, expected):
    state = _card_private_mapping(Path(RUNTIME_DIR) / "child-agents" / f"{session}.json")
    if (state.get("agent_name") != session or state.get("program") != kind
            or state.get("launch_origin") != "child"):
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This harness applies effort at launch"}
    directory = state.get("harness_state_dir")
    if not isinstance(directory, str):
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This agent has no saved native configuration"}
    owned = Path(RUNTIME_DIR) / "child-agents" / (session + ".harness")
    if (not os.path.isabs(directory) or not os.path.isdir(directory) or Path(directory).is_symlink()
            or owned.is_symlink() or not (Path(directory) == owned or Path(directory).parent == owned)):
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This agent has no saved native configuration"}
    document = _card_private_mapping(Path(directory) / "input.json", limit=256 * 1024)
    if not document or document.get("program", kind) != kind or document.get("agent_name", session) != session:
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This agent has no saved native configuration"}
    levels, _default = _native_effort_levels({**document, "program": kind})
    if kind == "dsh" and value == "none":
        value = "off"
    elif kind == "hermes" and value == "off":
        value = "none"
    if len(levels or ()) < 2 or value is not None and value not in levels:
        return {"ok": False, "error_code": "effort_not_declared",
                "error": "effort not supported for model"}
    if kind == "hermes":
        if value is None:
            return {"ok": False, "error_code": "effort_not_declared",
                    "error": "Choose a specific effort level"}
        return _apply_live_effort_text(session, kind, kind, value, expected)
    if _effort_record(state, "effort-capability.json").get("version") != 1:
        return {"ok": False, "error_code": "effort_not_live",
                "error": "This agent was launched before live effort support"}
    reset = value is None
    if reset:
        # "Reset" means the effort this child was launched with. Only a child
        # launched without one falls through to the adapter default.
        value = document.get("effort")
        if value == "none":
            value = "off"
        if value not in levels:
            value = None
    previous = _effort_record(state, "effort.json").get("revision")
    revision = previous + 1 if type(previous) is int and previous > 0 else 1
    # The roster's revision is derived from the pane and process incarnation.
    # Recompute it on the current launch after reading the effort records.
    if not _expected_action_launch(session, expected, kind):
        return {"ok": False, "error": "The agent changed. Refresh to continue"}
    try:
        written = _write_effort_state(directory, value, revision)
    except OSError:
        return {"ok": False, "error": "Could not save the effort change"}
    return {"ok": True, "session": session, "action": "effort",
            "pending": True, "reset": reset, "value": value,
            "revision": written["revision"]}


def _launch_model_choice(session, state, document, model):
    """Check a stopped agent's next model exactly as New agent does, without launching."""
    program = state["program"]
    fields = {"model": model, "provider": "gemini" if program == "antigravity" else
              "codex" if program in _CODEX_PROGRAMS else "claude"}
    native = program in harness_runtime.HARNESSES
    if native:
        fields.update(provider=document["backend_id"], harness=program, dir=document["cwd"])
        # A Local model lives on a server: stay on the current one if it has the model.
        catalog = _standard_catalog_module().discover_catalog(
            _spawn_catalog_providers(), os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"), mode="legacy")
        rows = [row for provider in catalog if provider.get("id") == fields["provider"]
                for row in provider.get("models") or [] if row.get("id") == model and row.get("url_key")]
        if rows:
            row = next((row for row in rows if row["url_key"] == document.get("url_key")), rows[0])
            fields.update(url_index=row["url_index"], url_key=row["url_key"])
    checked = do_spawn({**fields, "standalone": True, "task": "model check", "dry_run": True}, model_only=True)
    if not checked.get("ok"):
        unavailable = checked.get("error") in (
            "configured URL/model selection is unavailable", "model and harness are unavailable")
        raise ValueError(f"{model} is not available for {session}. Choose a model that New agent lists for the same harness"
                         if unavailable else checked.get("error") or "This model is not available")
    chosen = {"model": checked["model"], "effort": checked.get("effort") or None}
    if native:
        manifest = os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG") or document["manifest_file"]
        runner = _standard_catalog_module().thin_launcher().selection(
            manifest, program, fields["provider"], chosen["model"], chosen["effort"],
            fields.get("url_index"), None, fields.get("url_key"), document.get("dsh_approval_mode"))
        chosen["connection"] = {key: runner[key] for key in ("url_index", "server_url", "url_key") if key in runner}
    return chosen


def _claude_asks_first(session):
    """Claude's footer after a start. A model without auto mode falls back to asking, silently."""
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        mode = re.search(r"(?m)^\s*(?:⏵⏵|⏸)\s+(\S.{0,40}?) on\b", "\n".join(
            (_runtime_screen(f"={session}:") or "").rstrip().splitlines()[-4:]))
        if mode:
            return mode[1] == "manual mode"
        time.sleep(0.5)
    return False


def _jump_with_model(session, module, model, *, open_terminal):
    """Resume a stopped agent's conversation, under the same name, on another model of its harness."""
    runtime, found = Path(RUNTIME_DIR), lookup_agent(session)
    state = _card_private_mapping(runtime / "child-agents" / f"{session}.json")
    program = state.get("program")
    if _child_session_live(session, module.boot_time()) is not False and (
            program == "antigravity" or (found or {}).get("category") != "finished"):
        return {"ok": False, "error": f"{session} is still open. Exit it first, then resume it on {model}"}
    capability = _resume_capability(session, program, category=(found or {}).get("category") or "gone", open_terminal=False)
    if capability != "ready":
        return _resume_unavailable(capability)
    document = module.native_resume_input(runtime, state) if program in harness_runtime.HARNESSES else {}
    chosen = _launch_model_choice(session, state, document, model)
    if program == "antigravity":  # Its resume only authenticates the Mail row, and keeps the old model name.
        row = _resume_registration(session, {program})
        _register_claude_resume(session, {**row, "model": chosen["model"]}, state["registration_token"])
    previous = module.set_launch_model(runtime, session, chosen["model"], effort=chosen["effort"],
                                       connection=chosen.get("connection"))
    flag = {} if document or program == "antigravity" else {"launch_model": chosen["model"]}
    result = {}
    try:
        result = _do_jump(session, open_terminal=open_terminal, **flag)
    finally:  # An unconfirmed start may be open on the new model.
        if previous and not (result.get("ok") or result.get("resume_confirmation_pending")):
            module.set_launch_model(runtime, session, **previous)
    if result.get("ok"):
        # Claude and Codex get only the model as a flag, so their CLI picks the effort.
        result.update(model=chosen["model"], effort="default" if flag else chosen["effort"] or "default")
        if program in {"claude", "claude-code"} and _claude_asks_first(session):
            result["warning"] = "; ".join(filter(None, (
                result.get("warning"), "Permissions are now in manual mode: the agent stops and asks before edits and commands")))
    return result


def do_jump(session: str, *, open_terminal: bool | None = None, model=_TOOLS_UNSET,
            base=_TOOLS_UNSET, tools=_TOOLS_UNSET, permission=_TOOLS_UNSET, check_only=_TOOLS_UNSET,
            expected_start=_TOOLS_UNSET, resume_expected=_TOOLS_UNSET) -> dict:
    """A tools request selects tools for a stopped agent's next launch."""
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]+", session):
        return {"ok": False, "error": "invalid session name"}
    requested = base is not _TOOLS_UNSET or tools is not _TOOLS_UNSET
    resume_options = {}
    if resume_expected is not _TOOLS_UNSET:
        if (requested or permission is not _TOOLS_UNSET or open_terminal is not False
                or not _valid_resume_expected(resume_expected)):
            return {"ok": False, "error": "Invalid stopped conversation proof"}
        resume_options["resume_expected"] = resume_expected
    if expected_start is not _TOOLS_UNSET and permission is _TOOLS_UNSET:
        return {"ok": False, "error": "A launch proof requires a permission request"}
    if check_only is not _TOOLS_UNSET and (type(check_only) is not bool or permission is _TOOLS_UNSET):
        return {"ok": False, "error": "check_only requires a permission request and a boolean value"}
    if permission is not _TOOLS_UNSET:
        if requested:
            return {"ok": False, "error": "permission cannot be combined with base or tools"}
        if not _valid_permission_request(permission):
            return {"ok": False, "error": "permission requires a history_session_id and valid permission settings"}
        if "approval_mode" in permission and (
                open_terminal is not False
                or (check_only is True and ("review" in permission or not isinstance(expected_start, str)
                                            or expected_start == "stopped"))
                or (check_only is not True and ("review" not in permission or expected_start != "stopped"))):
            return {"ok": False, "error": "Approval changes need a verified live review and stopped resume"}
        requested = True
    audit = {"tools_change": "not_started"}

    def report(result):
        if permission is not _TOOLS_UNSET and check_only is not True:
            phase = audit["tools_change"]
            event = {"operation": "permission-restart", "recipient": session,
                     "status": ("warning" if result.get("warning") else "ok") if result.get("ok") else "error",
                     "reason": result.get("error") or result.get("warning"),
                     "tools_change": phase, "tools_change_cleared": audit.get("tools_change_cleared"),
                     "tools_change_reason": audit.get("tools_change_reason")}
            if "approval_mode" in permission:
                event.update(previous_approval=permission["previous_approval"], approval_mode=permission["approval_mode"])
            print("[orrery action] " + json.dumps(event), file=sys.stderr, flush=True)
        return result

    managed = os.path.lexists(os.path.join(RUNTIME_DIR, "child-agents", f"{session}.json"))
    if model is not _TOOLS_UNSET and (requested or resume_options or not isinstance(model, str) or not model or not managed):
        return {"ok": False, "error": "model needs a model name and an agent that ORRERY started, without other changes"}
    if not requested and not managed:
        return _do_jump(session, open_terminal=open_terminal, **resume_options)
    try:
        module = _child_resume_module()
        with module.tools_change_lock(pathlib.Path(RUNTIME_DIR), session):
            if requested:
                return report(_jump_with_tools(session, module, base=base, tools=tools,
                                               permission=None if permission is _TOOLS_UNSET else permission,
                                               open_terminal=open_terminal, check_only=check_only is True, audit=audit,
                                               **({"expected_start": expected_start} if expected_start is not _TOOLS_UNSET else {})))
            if model is not _TOOLS_UNSET:
                return _jump_with_model(session, module, model, open_terminal=open_terminal)
            return _do_jump(session, open_terminal=open_terminal, **resume_options)
    except _ResumeCapabilityError as exc:
        return report(_resume_unavailable(exc.code))
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return report({"ok": False, "error": str(exc), "resume_capability": "config_unrestorable"})


def _permission_stopped_terminal(session, sessions):
    """Only a single, idle shell may be replaced after a direct agent exits."""
    live = sessions.get(session)
    if not live or not re.fullmatch(r"\$\d+", live.get("session_id", "")):
        return None
    row = lookup_agent(session, sessions=sessions)
    if not row or row.get("category") != "finished" or row.get("running") is not False:
        return None
    pane = _tmux(["list-panes", "-s", "-t", live["session_id"], "-F",
                  "#{pane_pid}|#{pane_current_command}"]).strip()
    match = re.fullmatch(r"([1-9]\d*)\|(?:zsh|bash|sh|fish|ksh|dash|tcsh|csh)", pane)
    if not match:
        return None
    measured = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True,
                              text=True, timeout=3, check=True)
    tree = _parse_process_tree(measured.stdout)
    pid = int(match[1])
    if tree is None or pid not in tree[0] or tree[1].get(pid):
        return None
    return f"{live['session_id']}|{live['created']}|{live['server_pid']}"


def _jump_with_tools(session, module, *, base, tools, open_terminal, audit, permission=None, check_only=False,
                     expected_start=_TOOLS_UNSET):
    boot = module.boot_time()
    live = _child_session_live(session, boot)
    if live is None:
        return {"ok": False, "error": "Cannot confirm whether the agent has stopped"}
    husk = None
    sessions = tmux_state() if live and (check_only or permission and permission.get("adopt")) else {}
    if live and not check_only:
        if permission and permission.get("adopt"):
            husk = _permission_stopped_terminal(session, sessions)
        legacy = lookup_agent(session) if permission is None else None
        if not husk and (not legacy or legacy.get("category") != "finished"):
            return {"ok": False, "error": "Exit the agent and confirm it has stopped before changing tools"}
    selection = _child_tools_module()
    runtime = pathlib.Path(RUNTIME_DIR)
    browser_warning = ""
    approval = permission and permission.get("approval_mode")
    if permission is not None:
        sid = permission["history_session_id"]
        current = sessions.get(session)
        if check_only and live and not current:
            return {"ok": False, "error": _PERMISSION_HISTORY_UNVERIFIED}
        program, provider, state, record, saved, cwd = _permission_resume_material(session, sid, live=current)
        if approval:
            if (provider != "dsh" or not hasattr(module, "native_approval")
                    or check_only and not current):
                raise ValueError("Approval change requires a managed dsh launch")
            document = module.native_resume_input(runtime, state)
            if approval == "auto-review":
                if not document.get("manifest_file") or not document.get("model"):
                    raise ValueError("Auto review requires a configured dsh launch")
                _standard_catalog_module().thin_launcher().selection(
                    document["manifest_file"], provider, document["backend_id"], document["model"],
                    document.get("effort"), document.get("url_index"), document.get("server_url"),
                    document.get("url_key"), approval)
            if module.native_approval(document) != permission["previous_approval"]:
                raise ValueError("The approval mode changed. Refresh to continue")
        old = {"base": saved["base"], "tools": saved["tools"]}
        adopt = state.get("permission_adoption") == sid and not os.path.lexists(
            runtime / "child-agents" / f"{session}.json")
        if adopt != (permission.get("adopt") is True):
            raise ValueError("Confirm the transition to a managed launch in the permission dialog" if adopt
                             else "The launch changed. Choose permissions again")
    else:
        adopt = False
        program = _agent_program(session)
        provider = "codex" if program in _CODEX_PROGRAMS else "claude" if program in {"claude", "claude-code"} else None
        if provider is None:
            return {"ok": False, "error": "Tools changes require a retained Claude or Codex CLI child"}
        if base is not _TOOLS_UNSET and base not in ("default", "mail-only"):
            return {"ok": False, "error": "base must be default or mail-only"}
        if tools is not _TOOLS_UNSET and not isinstance(tools, dict):
            return {"ok": False, "error": "tools must be an object"}
        if provider == "codex":
            path = _codex_transcript_path(session)
            sid, cwd = _codex_meta(path) if path else (None, None)
            registration = _codex_registration(session)
            if not path or not registration or not sid or not cwd:
                return {"ok": False, "error": "The child's conversation and registration cannot be verified"}
            provenance, error = _codex_resume_provenance(session, registration=registration, transcript_path=path)
            if error or not provenance or provenance.get("launch_origin") != "child":
                return {"ok": False, "error": "Tools changes require a retained child conversation"}
            state = module.inspect_retained(runtime, session, agent_id=registration["agent_id"],
                                            project_key=registration["project_key"], program=registration["program"])
            record = runtime / "child-agents" / f"{session}.tools.json"
            saved = selection.read_codex_record(str(record))
            old = saved or {
                "base": "mail-only" if state["codex_mcp_profile"] == "orrery-only" else "default", "tools": {}}
        else:
            if _claude_conversation_reason(session)[1]:
                if base not in (_TOOLS_UNSET, "default"):
                    return {"ok": False, "error": "Conversation-only resume requires base default"}
                return _do_jump(session, open_terminal=open_terminal,
                                conversation_tools={} if tools is _TOOLS_UNSET else tools)
            path = _transcript_path(session)
            sid = os.path.basename(path)[:-6] if path else ""
            cwd = _transcript_cwd(path) if path else ""
            if not sid or not cwd:
                return {"ok": False, "error": "Tools changes require a retained child conversation"}
            _registration, _token, state = _claude_resume_material(session)
            if state is None or "_legacy_sha256" in state:
                return {"ok": False, "error": "Tools changes require a retained child conversation"}
            policy = _claude_chrome_policy_module()
            record = pathlib.Path(policy.session_path(str(runtime / "child-agents"), session, sid))
            saved = policy.session_record(str(record.parent), session, _claude_launch_sid(session, sid, path))
            old = {"base": saved["base"], "tools": saved["tools"]} if saved else {"base": "default", "tools": {}}
    if (provider == "claude" and saved and saved["claude_chrome"]
            and not {"browser", "browser_mode"}.intersection(old["tools"])):
        old = {**old, "tools": {**old["tools"], "browser": {"device": saved["chrome_device"]}}}
    if permission is None:
        spec = selection.normalize(old["base"] if base is _TOOLS_UNSET else base,
                                   old["tools"] if tools is _TOOLS_UNSET else tools)
        selection.check_provider(spec, provider)
    if provider in harness_runtime.HARNESSES:
        config = selection.native_codex_config(resume=module)
    elif provider == "codex":
        source = pathlib.Path(os.path.expanduser(os.environ.get("CODEX_HOME", "").strip() or "~/.codex"))
        config_path = source / "config.toml"
        config = module._toml().loads(config_path.read_text()) if config_path.exists() else {}
        overlay = os.environ.get("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "").strip()
        if overlay:
            try:
                extra = module._toml().loads(pathlib.Path(overlay).read_text())
                module._drop_protected_overlay_tables(extra)
                module._deep_merge(config, extra)
            except (ValueError, OSError):
                pass  # Same optional overlay contract as build-home.
    claude_json = _env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json")
    keep_browser_off = (provider == "claude" and bool(saved and saved.get("browser_disabled"))
                        and tools is _TOOLS_UNSET)
    if permission is not None:
        if provider in {*harness_runtime.HARNESSES, "antigravity"} and "browser_use" in permission:
            permission = {"history_session_id": sid, "browser_mode": "personal" if permission["browser_use"] else "off"}
        if provider == "codex":
            servers = config.get("mcp_servers")
        elif provider == "antigravity":
            servers = {}
        else:
            servers = selection.claude_mcp_definitions(claude_json, cwd)
            if provider in harness_runtime.HARNESSES:
                servers = {**(config.get("mcp_servers") or {}), **servers}
        wsl_agy = provider == "antigravity" and _is_wsl()
        if wsl_agy and permission.get("computer_use") in ("view", "control"):
            reason = _spawn_computer_catalog().get("computer_use_reason")
            if reason:
                raise ValueError(reason)
        selected_browser = permission.get("personal_browser")
        if selected_browser:
            browser_warning = _check_managed_personal_browser(selected_browser)["reason"]
        elif permission.get("browser_mode") == "personal" and (browser := old["tools"].get("personal_browser")):
            # A restart with the current permission keeps the browser recorded
            # for this conversation. The launch planner rechecks that browser.
            permission = {**permission, "personal_browser": browser}
        spec = selection.normalize(old["base"], old["tools"] if approval else selection.change_permission(
            old["tools"], permission, servers, managed_screen=wsl_agy))
        if not selected_browser and (browser := spec["tools"].get("personal_browser")):
            browser_warning = _check_managed_personal_browser(browser, match_preferences=False)["reason"]
        if (permission.get("browser_mode") == "personal"
                and "personal_browser" not in permission and provider in _PERSONAL_BROWSER_HARNESSES):
            status = _personal_browser_status(
                {provider}, selection, config if provider == "codex" else {},
                allow_cached=False)
            if provider in status:
                browser_warning = status[provider]["reason"]
                if browser_warning != chrome_readiness.APPROVAL_REASON:
                    raise ValueError(browser_warning)
        if provider == "claude":
            selection.check_provider(spec, provider)
            if "browser_mode" in permission:
                keep_browser_off = permission["browser_mode"] == "off"
            elif "browser_use" in permission:
                keep_browser_off = not permission["browser_use"]
    elif tools is not _TOOLS_UNSET and (browser := spec["tools"].get("personal_browser")):
        _check_managed_personal_browser(browser)
    managed_ego = spec["tools"].get("browser_mode") == "ego" and selection.ego_on_wsl()
    if permission and permission.get("browser_mode") == "ego":
        # WSL check_ego_launch below already probes the live profile list.
        spec["tools"] = _resolve_ego_profile(spec["tools"], selection, check_live=not managed_ego)
    if managed_ego:
        if adopt:
            raise ValueError("ego lite on WSL2 requires an existing managed launch.")
        if provider in harness_runtime.HARNESSES:
            document = module.native_resume_input(runtime, state)
            if approval:
                document = {**document, "dsh_approval_mode": approval}
            _native_prepare_options(_standard_catalog_module().thin_launcher(), state, document, spec,
                                    child_sandbox=_child_sandbox_mode(), ego_resume=True)
        else:
            standalone = bool(state.get("codex_standalone") or state.get("gemini_launch", {}).get("standalone"))
            sandbox = _ego_launch_sandboxes(standalone=standalone).get(provider)
            selection.check_ego_launch(spec, provider=provider, sandbox=sandbox,
                                       standalone=standalone, managed_resume=True)
    if provider == "antigravity":
        agy = _gemini_interactive_module(str(Path(HOOKS_DIR) / "gemini_interactive.py"))
        # A check_only request is the display forecast; the same call without
        # check_only is the permission change and stays fresh.
        agy["validate_permission_selection"](runtime, state, spec,
                                             allow_cached=bool(check_only))
        plan = state["gemini_launch"]
        candidate = {"version": 1, "agent_id": state["agent_id"], "workspace": plan["cwd"],
                     "workspace_file_id": plan["workspace_file_id"], "history_session_id": sid,
                     "selection": spec, "computer_use_changed": "computer_use" in permission}
        profile = None
    elif provider in harness_runtime.HARNESSES:
        selection.native_plan(spec, cwd=cwd, claude_json=claude_json, codex_config=config,
                              **({"managed_ego": True} if managed_ego else {}))
        if check_only:
            # Display forecast only; no launch or binding is created.
            selection.check_screen_relay(spec, allow_cached=True)
        candidate = {"version": 1, "agent_id": state["agent_id"], "state_dir": state["harness_state_dir"],
                     "history_session_id": sid, "selection": spec}
        if approval:
            candidate.update(approval_mode=approval, previous_approval=permission["previous_approval"])
        profile = None
    elif provider == "codex":
        selection.codex_apply(config, spec)
        candidate = {"version": selection.CODEX_RECORD_VERSION, **spec}
        profile = "orrery-only" if spec["base"] == "mail-only" else "inherit"
    else:
        keep_personal_device = (saved and spec["tools"].get("browser_mode") == "personal"
                                and (permission is not None and not {"browser_mode", "browser_use"} & permission.keys()
                                     or permission is None and tools is _TOOLS_UNSET))
        saved_device = saved["chrome_device"] if keep_personal_device else ""
        chrome, device = selection.merge_chrome(spec, False, saved_device)
        selection.claude_plan(spec, cwd=cwd, chrome=chrome, claude_json=claude_json)
        candidate = {"version": 4, "agent_name": session, "session_id": sid,
                     "launch_id": secrets.token_hex(16), "standalone": bool(saved and saved["standalone"]),
                     "claude_chrome": chrome,
                     "chrome_device": device, **spec}
        if keep_browser_off:
            candidate["browser_disabled"] = True
        profile = None
    if expected_start is not _TOOLS_UNSET and not _expected_action_launch(
            session, expected_start, program, allow_stopped=True):
        return {"ok": False, "error": "The session launch changed. Choose permissions again"}
    if check_only:
        if provider in {"claude", "codex"}:
            # Display forecast only; the action path below is not taken.
            selection.check_screen_relay(spec, allow_cached=True)
        if provider == "codex":
            install_home = os.environ.get("AGENTSTACK_HOME") or os.path.dirname(HERE)
            if not _codex_resume_available(install_home):
                return _resume_unavailable("cli_missing")
            if not adopt:
                _codex_resume_child_home(session, state, allow_active=bool(current))
        elif provider == "claude":
            if not os.path.isfile(ABS_CLAUDE):
                return _resume_unavailable("cli_missing")
            runner = _claude_resume_proxy_runner()
            if not (os.access(runner, os.X_OK) and os.path.isfile(os.path.join(HOOKS_DIR, "cleanup-child-agent.sh"))):
                return _resume_unavailable("config_unrestorable")
        if provider != "codex":
            owner_parameters = _mcp_tool_parameters("register_agent")
            if owner_parameters is None or "existing_agent_id" not in owner_parameters:
                return {"ok": False, "error": "ORRERY Mail could not confirm existing-owner resume support"}
        return {"ok": True, "action": "validated",
                **(_approval_review(session, state, document, permission, True) if approval else {}),
                **({"warning": browser_warning} if browser_warning else {})}
    if approval:
        _approval_review(session, state, document, permission, False)
    generation = module.begin_tools_change(runtime, session, state, record, candidate, profile,
                                           **({"adopt": True} if adopt else {}))
    audit["tools_change"] = "pending"
    audit["tools_change_cleared"] = False

    def finish(commit):
        try:
            module.finish_tools_change(runtime, session, generation, commit=commit)
        except Exception as exc:
            audit["tools_change_reason"] = str(exc)
            persisted = _card_private_mapping(runtime / "child-agents" / f"{session}.json")
            if persisted:
                audit["tools_change_cleared"] = "tools_change_generation" not in persisted
            raise
        audit["tools_change"] = "committed" if commit else "rolled_back"
        audit["tools_change_cleared"] = True

    try:
        with module.owned_tools_change(generation):
            _invalidate_resume_capability_cache(session)
            if permission is None:
                result = _do_jump(session, open_terminal=open_terminal)
            elif (husk is None and _child_session_live(session, boot) is not False
                  or husk is not None and _permission_stopped_terminal(session, tmux_state()) != husk):
                result = {"ok": False, "error": "Cannot confirm that the child is still stopped"}
            else:
                capability = _resume_capability(session, program, category="gone", open_terminal=open_terminal)
                result = (_resume_unavailable(capability) if capability != "ready" else
                          do_resume(session, open_terminal=open_terminal, expected_history_session_id=sid,
                                    **({"permission_husk": husk} if husk else {})))
        if result.get("ok") and result.get("action") != "resumed":
            result = {"ok": False, "error": "The child became active before the tools-changing resume"}
    except Exception:
        # Only this generation may restore the previous selection/config.
        finish(False)
        raise
    if result.get("ok") and browser_warning:
        result["warning"] = " · ".join(filter(None, (result.get("warning"), browser_warning)))
    if result.get("ok"):
        try:
            finish(True)
        except Exception:
            # Launch has already been accepted. Do not undo a selection used
            # by a running child or report that accepted launch as a failure.
            result = {**result, "warning": "; ".join(filter(None, (
                result.get("warning"), f"Tools change ({generation}) cleanup is pending; recover this generation before another resume")))}
    elif not result.get("resume_confirmation_pending"):
        finish(False)
    _invalidate_resume_capability_cache(session)
    if result.get("ok"):
        result = {**result, "tools_changed": True, "base": spec["base"], "tools": spec["tools"]}
    return result


def _do_jump(session: str, *, open_terminal: bool | None = None,
             conversation_tools: dict | None = None, resume_expected: dict | None = None,
             launch_model: str | None = None) -> dict:
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+", session or ""):
        return {"ok": False, "error": "invalid session name"}
    # Codex App lives outside tmux and its provider owns the safe activation
    # action.  Check it before the terminal-adapter gate. Keep the program
    # read-back for the finished-session policy below as well.
    program = _agent_program(session)
    if resume_expected is not None and (program != resume_expected["program"] or program == "codex-app"):
        return _resume_target_changed()
    if conversation_tools is not None and program not in {"claude", "claude-code"}:
        return {"ok": False, "error": "Claude resume prerequisites changed"}
    if program == "codex-app" and session in _codex_app_runtimes():
        # open:false asks for nothing to be brought forward (the embedded
        # cockpit asks before every jump): it is running, so say so and leave
        # the native app where it is.
        if open_terminal is False:
            return {"ok": True, "action": "already_running", "terminal": "codex-app"}
        return _open_codex_app(session)
    preference = {} if open_terminal is None else {"open_terminal": open_terminal}
    resume_options = dict(preference)
    if conversation_tools is not None:
        resume_options["conversation_tools"] = conversation_tools
    if launch_model:
        resume_options["launch_model"] = launch_model
    has_session = _has_session(session) if resume_expected is None else resume_expected["category"] == "finished"
    if not has_session:
        # tmux セッションが無い = retire済み/過去セッション(gone)。
        # UI の表示時点を信用せず、同じ capability を API 境界で再検査する。
        capability = _resume_capability(session, program, category="gone", **preference)
        if capability != "ready":
            return _resume_unavailable(capability)
        if resume_expected is not None:
            verified = _confirmed_resume_options(session, resume_expected)
            if verified is None:
                return _resume_target_changed()
            resume_options.update(verified)
        return do_resume(session, **resume_options)

    # tmux セッションは在るが、claude が死んで「素の zsh 残骸(husk)」だけが
    # 残っている場合がある(= category 'finished')。この husk に attach しても
    # 死んだシェルに繋がるだけで会話は復元しない。さらに do_resume へ流しても
    # `tmux new-session -A` が husk を掴んで resume コマンドを実行しないため、
    # 先に husk を kill してから do_resume で新規セッションを作る必要がある。
    # (2026-06-04「dashboard から resume が起こらない」報告の真因)
    # 信頼源は build_agents() の category（do_kill と同じ流儀。do_jump 内に
    # 独自 running 判定を書かない＝2026-05-20 自己kill 事故の教訓）。
    cat = "finished" if resume_expected is not None else None
    if resume_expected is None:
        try:
            found = lookup_agent(session)
            cat = found["category"] if found else None
        except Exception:  # noqa: BLE001
            cat = None
    # Claude/Codex finished sessions are husks whose provider-native resume
    # path can restore the conversation. Antigravity currently has no ORRERY
    # resume implementation; killing its surviving human shell here would turn
    # a harmless attachable shell into irreversible data loss. Preserve that
    # shell and let the normal terminal attach path handle the jump instead.
    if cat == "finished" and not program.startswith("antigravity"):
        # A provider husk is not a successful conversation resume.  When the
        # prerequisites fail, refuse the action but leave the shell intact:
        # attaching would report false success, while killing it would discard
        # the last recoverable artifact.
        capability = _resume_capability(session, program, category="finished", **preference)
        if capability != "ready":
            return _resume_unavailable(capability)
        if resume_expected is not None:
            verified = _confirmed_resume_options(session, resume_expected)
            if verified is None:
                return _resume_target_changed()
            return do_resume(session, replace_husk=True, **resume_options, **verified)
        if program.startswith("claude") or program in harness_runtime.HARNESSES:
            return do_resume(session, replace_husk=True, **resume_options)
        _tmux_run(['kill-session', '-t', f'={session}'], capture_output=True)
        return do_resume(session, **resume_options)

    if resume_expected is not None:
        return _resume_target_changed()
    if conversation_tools is not None:
        return {"ok": False, "error": "Exit the agent and confirm it has stopped before selecting tools"}
    if open_terminal is False:
        return {"ok": True, "action": "already_running", "terminal": "detached"}
    if _terminal_adapter() == "none":
        return _terminal_unsupported()

    # 1) Ghostty adapter では既存ウィンドウの前面化を試みる。
    if _focus_existing_terminal(session):
        return {
            "ok": True,
            "action": "raised",
            "detail": "既存ウィンドウを前面化",
            "terminal": "ghostty",
        }

    # 2) 対応端末で新規ウィンドウを開き、tmux attach -d で古いクライアントを外す。
    launch = _open_terminal_tmux(
        ["tmux", "attach", "-d", "-t", f"={session}"],
        title=session,
    )
    if launch.get("ok"):
        return {
            "ok": True,
            "action": "opened",
            "detail": "固定タイトル付き新規ウィンドウで attach (-d)",
            "terminal": launch.get("adapter"),
        }
    return {"ok": False, "error": f"open 失敗: {launch.get('error')}"}


def do_kill(session: str, mode: str = "both") -> dict:
    """finished/gone エージェントを kill する。

    mode: 'tmux' (husk shell のみ kill) / 'retire' (ORRERY Mail soft retire のみ) /
          'both' (デフォ＝両方)。

    安全弁:
      - session 名 _valid() 必須、warm-*/pending-* は拒否
      - **build_agents() の category を信頼源**に finished/gone のみ許可。
        独自 running 判定を do_kill 内に書かない (2026-05-20 自己kill 事故)。
      - retire は soft (`agent.retired_at` を立てるだけ)。transcript JSONL は
        一切触れず、`claude --resume` も do_resume も後から動く
      - hard_delete は使わない (ORRERY Mail timestamp 情報を保持し
        _transcript_path() の finished-branch 探索を温存)
    """
    if mode not in ("both", "tmux", "retire"):
        return {"ok": False, "error": "invalid mode"}
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    if session.startswith("warm-") or session.startswith("pending-"):
        return {"ok": False, "error": "warmup/pending sessions are protected"}

    # category check: build_agents() を信頼源にして finished/gone のみ許可。
    # 過去の事故 (2026-05-20): do_kill 内の独自 running 判定が cmd チェック
    # のみで title 活動グリフ条件を抜かしており、SwiftFaraday(自分自身)を
    # kill する事故が発生。build_agents の compound 判定 (cmd OR activity
    # glyph) を信頼源として再利用する。
    target = None
    bridge = None
    verified_bridges = []
    try:
        sessions = tmux_state()
        has_pane = session in sessions
        target = lookup_agent(session, sessions=sessions)  # by name: however old the agent is
        if target is not None and not target.get("running"):
            profiles = _persistent_profiles().get(session, [])
            verified_bridges = _verified_persistent_bridges({session: profiles}).get(session, [])
            bridge = verified_bridges[0] if len(verified_bridges) == 1 else None
            if has_pane and verified_bridges and (mode != "retire" or bridge is not None):
                pane_tree = _process_tree_snapshot(fresh=True)
                if pane_tree is None and mode != "retire":
                    return {"ok": False,
                            "error": f"could not verify the process tree for '{session}' - refusing to kill",
                            "category": target.get("category")}
                if bridge is not None and _bridge_pid_in_pane(bridge.pid, sessions[session], pane_tree):
                    target = {**target, "category": "agent", "running": True}
    except Exception as e:
        return {"ok": False, "error": f"failed to enumerate agents: {e}"}
    if target is None:
        return {"ok": False, "error": f"agent '{session}' not found"}
    running_error = f"agent '{session}' is running - refusing to kill"
    if target.get("running"):
        return {"ok": False,
                "error": running_error,
                "category": target.get("category")}
    if (mode == "tmux" and not has_pane and bridge is not None
            and target.get("mail_agent_id") == bridge.agent_id):
        return {"ok": False, "error": running_error, "category": "agent"}
    # attached=True は「人間が現に画面で見ている tmux client がいる」状態。
    # running 判定が /compact 等で false negative になっても、attached は
    # tmux 直接シグナルで信頼できる。2026-05-20 SilverBoltzmann kill 起点の
    # SwiftFaraday 連鎖事故の真因はここの穴 (running=False かつ attached=True
    # で kill ボタンが出てしまった)。defense in depth として独立ガード化。
    if target.get("attached"):
        return {"ok": False,
                "error": f"agent '{session}' has an attached tmux client "
                         "- refusing to kill (detach first)",
                "category": target.get("category")}
    if target["category"] not in ("finished", "gone"):
        return {"ok": False,
                "error": f"agent '{session}' category={target['category']} "
                         "- only finished/gone are killable"}

    actions = []

    # 1) retire 先 (ORRERY Mail の retired_at を立てる)
    if mode in ("both", "retire"):
        project_key = _project_key()
        if not project_key:
            actions.append("retire-no-project-key")
            row = None
        else:
            try:
                with _db() as conn:
                    conn.row_factory = sqlite3.Row
                    row = conn.execute(
                        f"SELECT a.id, {_retired_at_select()} FROM agents a "
                        "JOIN projects p ON a.project_id=p.id "
                        "WHERE a.name=? AND p.human_key=?",
                        (session, project_key),
                    ).fetchone()
            except Exception as e:
                row = None
                actions.append(f"retire-db-err:{e}")
        if row is None:
            actions.append("retire-no-record")
        elif row["retired_at"]:
            actions.append("retire-already")
        elif any(row["id"] == match.agent_id for match in verified_bridges):
            actions.append("retire-running")
            if mode == "retire" or not has_pane:
                return {"ok": False, "error": running_error, "category": "agent", "actions": actions}
        else:
            # `retire_agent` is the published MCP tool; loopback callers may
            # soft-retire without the registration token. The old mail UI's
            # `/mail/api/retire-agent` route is not served by ORRERY Mail
            # (404), which left DECK's RETIRE killing tmux but never retiring.
            retired = _mcp_call(
                "retire_agent",
                {"project_key": project_key, "agent_name": session},
                timeout=8,
            )
            actions.append("retired" if retired.get("ok")
                           else f"retire-err:{retired.get('error')}")

    # 2) tmux kill (husk shell があれば)
    if mode in ("both", "tmux"):
        if _has_session(session):
            r = _tmux_run(['kill-session', '-t', f'={session}'], capture_output=True, text=True)
            actions.append("tmux-killed" if r.returncode == 0
                           else f"tmux-fail:{r.stderr.strip()}")
        else:
            actions.append("tmux-absent")

    return {"ok": True, "session": session, "mode": mode, "actions": actions}


# --------------------------------------------------------------------------- #
# do_spawn — dashboard から子エージェントを spawn する control panel 入口。
#   1) ORRERY Mail に HTTP/JSON-RPC で register_agent → child name 取得
#   2) /api/annotate ロジックで role/group を反映 (失敗しても続行)
#   3) HTTP/JSON-RPC で send_message → child inbox にタスクメッセージ投函
#   4) spawn_child.sh --pre-registered を background で起動 (tmux + terminal)
#   観測専用だった dashboard を control plane として完結させる。
# --------------------------------------------------------------------------- #
MCP_HTTP_URL = _env_text(
    "AGENTSTACK_MCP_URL", "http://127.0.0.1:18765/mcp"
)
SPAWN_SCRIPT = _env_path(
    "AGENTSTACK_SPAWN_SCRIPT",
    os.path.join(HOOKS_DIR, "spawn_child.sh"),
)
SOURCE_REPO = HERE  # vault 外、自前 git の親 repo
# Claude Code の local catalog が使えない場合の bundled fallback。
# _SPAWN_MODELS は既存 extension との互換性のため mapping のまま保つ。
# The bundled candidates are the alias table's current models plus the
# previous generation, so no second copy of the generation names lives here.
_SPAWN_MODELS = {
    model: ("claude-code", model)
    for model in (*_CLAUDE_BUNDLED_ALIASES.values(), "claude-sonnet-5", "claude-opus-5")
}


def _claude_spawn_default_model() -> str:
    """What the CLI launcher runs for an omitted model: the current Opus.

    It follows the local catalog's designated Opus (its "main" row), never the
    first entry of a list, so an allow-list's order still cannot change it.
    """
    return _claude_alias_default()
_CODEX_DEFAULT_MODEL = codex_models.DEFAULT_MODEL
_CODEX_DEFAULT_MODELS = codex_models.DEFAULT_MODELS
_CODEX_EFFORTS = codex_models.EFFORTS
SPAWN_SCIENTISTS_SCRIPT = os.path.join(os.path.dirname(HERE), "bin", "lib", "agentstack-scientists.sh")


def _claude_catalog():
    catalog = _resolve_claude_catalog(tuple(_SPAWN_MODELS))
    if catalog.source == "override" or catalog.error:
        return catalog  # An explicit allow-list is never widened.
    # What the aliases launch is a candidate even when the catalog that named
    # it has gone stale, so the picker's default matches the launcher's and
    # newer alias defaults appear ahead of bundled fallback models.
    extra = tuple(model for model in _claude_alias_models() if model not in catalog.models)
    return _dataclass_replace(catalog, models=extra + catalog.models) if extra else catalog


def _claude_models() -> list[str]:
    return list(_claude_catalog().models)


def _claude_default_model(models: list[str]) -> str:
    default = _claude_spawn_default_model()
    if default in models:
        return default
    return ""  # A restrictive override requires an explicit choice, not a new default.


def _codex_models() -> list[str]:
    """Candidates only; explicit authorization is checked at launch time."""
    return list(codex_models.candidate_models())


def _agent_name_comparison_key(name: str) -> str:
    """Normalize only for identity comparisons across stock/local servers.

    Legacy Mail preserved ``Adjective-Scientist`` while some local
    deployments deterministically remove the hyphen.  API calls, tmux names,
    and credential paths must keep the register_agent read-back verbatim; this
    helper is deliberately limited to occupancy/duplicate comparisons.
    """
    return (name or "").replace("-", "").casefold()


def _spawn_name_keys(name: str):
    return (_agent_name_comparison_key(name),)


def _spawn_occupied_name_keys() -> set[str] | None:
    if not os.path.exists(DB_PATH):
        return None
    try:
        with _db() as con:
            return {key for (name,) in con.execute("SELECT name FROM agents")
                    if isinstance(name, str) for key in _spawn_name_keys(name)}
    except sqlite3.Error:
        return None


def _spawn_name_status(name: str, occupied: set[str] | None = None) -> str:
    """Return available/occupied/unknown; database failures fail closed."""
    if not name:
        return "unknown"
    if occupied is None:
        occupied = _spawn_occupied_name_keys()
    if occupied is None:
        return "unknown"
    return "occupied" if occupied.intersection(_spawn_name_keys(name)) else "available"


def _spawn_name_vocabulary() -> tuple[list[str], list[str]]:
    """Load the launcher-owned scientist/adjective vocabulary once."""
    if sys.platform == "win32":
        from scripts.windows.spawn_catalog import load_vocabulary
        try:
            return load_vocabulary(SPAWN_SCIENTISTS_SCRIPT)
        except ValueError:
            return [], []
    try:
        output = subprocess.run(
            [
                "bash", "-c",
                'source "$1" && ags_scientist_list && printf "\\036" && '
                'ags_adjective_list',
                "suggest-name", SPAWN_SCIENTISTS_SCRIPT,
            ],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return [], []
    scientists_raw, separator, adjectives_raw = output.partition("\036")
    if not separator:
        return [], []
    scientists = [
        line.strip() for line in scientists_raw.splitlines() if line.strip()
    ]
    adjectives = [
        line.strip() for line in adjectives_raw.splitlines() if line.strip()
    ]
    return scientists, adjectives


def suggest_spawn_name(scientist: str, attempts: int = 20) -> str | None:
    """Pick an available Adjective-Scientist name; unknown fails closed."""
    if not re.fullmatch(r"[A-Za-z]{2,63}", scientist or ""):
        return None
    scientists, adjectives = _spawn_name_vocabulary()
    if scientist not in scientists:
        return None
    for adjective in secrets.SystemRandom().sample(adjectives, min(attempts, len(adjectives))):
        candidate = f"{adjective}-{scientist}"
        if _spawn_name_status(candidate) == "available":
            return candidate
    return None


def suggest_spawn_adjectives(scientist: str) -> list[str] | None:
    """Check all adjective suggestions against the same identities as Launch."""
    if not re.fullmatch(r"[A-Za-z]{2,63}", scientist or ""):
        return None
    scientists, adjectives = _spawn_name_vocabulary()
    if scientist not in scientists:
        return None
    occupied = _spawn_occupied_name_keys()
    if occupied is None:
        return None
    return [adjective for adjective in adjectives
            if _spawn_name_status(f"{adjective}-{scientist}", occupied) == "available"]


def _suggest_any_spawn_name(attempts: int = 75) -> str | None:
    """Generate a safe explicit name for AUTO spawn instead of MCP auto-name.

    A stock server can return a separator-less auto-name that is later coerced
    on token-bearing re-registration.  Supplying an available hyphenated name
    keeps registration idempotent, while read-back still follows local servers
    that remove the separator.
    """
    scientists, adjectives = _spawn_name_vocabulary()
    candidates = [
        f"{adjective}-{scientist}"
        for adjective in adjectives
        for scientist in scientists
    ]
    for candidate in secrets.SystemRandom().sample(
            candidates, min(attempts, len(candidates))):
        if _spawn_name_status(candidate) == "available":
            return candidate
    return None


def _spawn_roots() -> list[str]:
    raw_roots = os.environ.get("AGENTSTACK_SPAWN_ROOTS", "").split(":")
    roots = raw_roots if any(raw_roots) else [os.path.expanduser("~")]
    return [os.path.realpath(os.path.expanduser(root)) for root in roots if os.path.isdir(os.path.expanduser(root))]


def _is_within_root(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:
        return False


_SPAWN_DIR_SUGGESTION_CAP = 500


def _valid_spawn_path_text(path):
    return isinstance(path, str) and all(ord(char) >= 32 and ord(char) != 127 for char in path)


def _resolve_spawn_directory(raw_path: str, *, roots: list[str] | None = None) -> tuple[str, str] | None:
    """Return the canonical path and its most specific configured root."""
    if roots is None:
        roots = _spawn_roots()
    raw_path = "" if raw_path is None else raw_path
    if not roots or not _valid_spawn_path_text(raw_path) or ".." in raw_path.split(os.sep):
        return None
    target = os.path.realpath(os.path.expanduser(raw_path or roots[0]))
    allowed_roots = [root for root in roots if _is_within_root(target, root)]
    if not allowed_roots or not os.path.isdir(target):
        return None
    return target, max(allowed_roots, key=len)


def _spawn_root_matches(path) -> bool:
    if not isinstance(path, str) or not os.path.isabs(path):
        return False
    resolved = _resolve_spawn_directory(path)
    return resolved is not None and resolved[0] == path


def _spawn_root_error() -> str:
    roots = ", ".join(_spawn_roots()) or "none"
    return f"Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS: {roots}"


def spawn_directory_suggestions(raw_path: str, *, mode: str = '') -> dict:
    """List visible child directories without allowing traversal outside configured roots."""
    roots = _spawn_roots()
    resolved = _resolve_spawn_directory(raw_path, roots=roots)
    scope = {"roots": roots} if mode else {}
    if mode and (home := _resolve_spawn_directory("~", roots=roots)) is not None:
        scope["home"] = home[0]
    if resolved is None:
        return {"path": None, "dirs": [], **scope}
    target, root = resolved
    if mode == 'scope':
        return {"path": target, "dirs": [], **scope}
    dirs: list[dict[str, str]] = []
    try:
        with os.scandir(target) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                try:
                    real_entry = os.path.realpath(entry.path)
                    if entry.is_dir(follow_symlinks=True) and _is_within_root(real_entry, root):
                        dirs.append({"name": entry.name, "path": real_entry})
                except OSError:
                    continue
    except OSError:
        return {"path": target, "dirs": [], **scope}
    dirs.sort(key=lambda item: item["name"].lower())
    # The page filters these by the typed prefix, so the cap must be large
    # enough to hold a whole directory listing: capped at 20, a vault with
    # 25 top-level folders could never suggest the last five, whatever was typed.
    return {"path": target, "dirs": dirs[:_SPAWN_DIR_SUGGESTION_CAP], "truncated": len(dirs) > _SPAWN_DIR_SUGGESTION_CAP, **scope}


def _spawn_directory_suggestions_query(raw_query: str, *, strict: bool = False) -> dict:
    fields = parse_qs(raw_query, keep_blank_values=True)
    mode = (fields.get('mode') or [''])[0]
    if (strict or 'mode' in fields) and (set(fields) - {'path', 'mode'}
            or any(len(values) != 1 for values in fields.values())
            or 'mode' in fields and (mode not in {'scope', 'browse'}
                or len((fields.get('path') or [''])[0]) > 4096)):
        raise ValueError('QUERY_INVALID')
    if not strict and 'mode' not in fields:
        path = next((value for value in fields.get('path', []) if value), '')
        return spawn_directory_suggestions(path)
    return spawn_directory_suggestions((fields.get('path') or [''])[0], mode=mode)


def _spawn_directory_presets() -> list[str]:
    raw_dirs = os.environ.get("AGENTSTACK_SPAWN_DIRS", "").split(":")
    return [value for value in raw_dirs if value]


_SPAWN_SEARCH_DEPTH = 4
_SPAWN_SEARCH_ENTRY_CAP = 12_000
_SPAWN_SEARCH_RESULT_CAP = 30
_SPAWN_SEARCH_TTL = 20
_SPAWN_SEARCH_SKIP = {"library", "node_modules", "__pycache__", "venv", "vendor"}
_SPAWN_SEARCH_LOCK = threading.Lock()
_spawn_search_cache = None


def _spawn_search_visible(name: str) -> bool:
    return not name.startswith(".") and name.casefold() not in _SPAWN_SEARCH_SKIP


def _index_spawn_directories(roots: tuple[str, ...]) -> tuple[set[str], bool]:
    seen = set(roots)
    pending = deque((root, 0) for root in roots)
    examined = 0
    while pending:
        path, depth = pending.popleft()
        try:
            # A previously queued directory may have been replaced by a symlink.
            if os.path.realpath(path) != path:
                continue
            with os.scandir(path) as entries:
                for entry in entries:
                    examined += 1
                    if examined > _SPAWN_SEARCH_ENTRY_CAP:
                        return seen, True
                    if not _spawn_search_visible(entry.name) or entry.path in seen:
                        continue
                    try:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    seen.add(entry.path)
                    if depth + 1 < _SPAWN_SEARCH_DEPTH:
                        pending.append((entry.path, depth + 1))
        except OSError:
            continue
    return seen, False


def spawn_directory_search(query: str, under: str | None = None) -> dict:
    """Match directory basenames within the configured scope or one allowed subtree."""
    query = unicodedata.normalize("NFC", query.strip()).casefold()
    if not query and under is None:
        return {"dirs": [], "truncated": False}
    target = None
    if under is not None:
        resolved = _resolve_spawn_directory(under) if under else None
        if resolved is None:
            raise ValueError("QUERY_INVALID")
        target, root = resolved
        parts = os.path.relpath(target, root).split(os.sep) if target != root else []
        if any(not _spawn_search_visible(part) for part in [os.path.basename(root), *parts]):
            return {"dirs": [], "truncated": False}
        scope = (target,)
    else:
        roots = set(_spawn_roots())
        roots.update(os.path.realpath(os.path.expanduser(preset))
                     for preset in _spawn_directory_presets()
                     if os.path.isdir(os.path.expanduser(preset)))
        scope = tuple(sorted(root for root in roots if _spawn_search_visible(os.path.basename(root))))
    if not query:
        return {"dirs": [], "truncated": False}

    global _spawn_search_cache
    with _SPAWN_SEARCH_LOCK:
        if (_spawn_search_cache is None or _spawn_search_cache[0] != scope
                or time.monotonic() >= _spawn_search_cache[1]):
            paths, truncated = _index_spawn_directories(scope)
            _spawn_search_cache = (scope, time.monotonic() + _SPAWN_SEARCH_TTL, paths, truncated)
        _, _, paths, truncated = _spawn_search_cache

    matches = []
    for path in paths:
        if path == target:
            continue
        name = os.path.basename(path) or path
        folded = unicodedata.normalize("NFC", name).casefold()
        if query in folded:
            matches.append((not folded.startswith(query), folded, path, name))
    matches.sort()
    return {
        "dirs": [{"name": name, "path": path} for _, _, path, name in matches[:_SPAWN_SEARCH_RESULT_CAP]],
        "truncated": truncated or len(matches) > _SPAWN_SEARCH_RESULT_CAP,
    }


def _spawn_directory_search_query(raw_query: str) -> dict:
    fields = parse_qs(raw_query, keep_blank_values=True)
    if ("q" not in fields or set(fields) - {"q", "under"}
            or any(len(values) != 1 for values in fields.values())
            or len(fields["q"][0]) > 255
            or len(fields.get("under", [""])[0]) > 4096):
        raise ValueError("QUERY_INVALID")
    return spawn_directory_search(fields["q"][0], fields.get("under", [None])[0])


_SPAWN_STATUS_CACHE: dict = {"ts": 0.0, "key": None, "data": {}}
_SPAWN_STATUS_TTL = 4.5
_SPAWN_STATUS_LOCK = threading.Lock()


def _spawn_scientist_statuses(
        adjectives: list[str], scientists: list[str]) -> dict[str, str]:
    """Report whether each scientist has at least one free adjective pairing.

    Read the agent roster once, then evaluate every dynamically-loaded
    adjective/scientist combination in Python.  This remains one SQL query even
    when the vocabulary grows beyond SQLite's traditional parameter limit.
    """
    if not adjectives or not scientists or not os.path.exists(DB_PATH):
        return {scientist: "unknown" for scientist in scientists}
    try:
        db_mtime = os.stat(DB_PATH).st_mtime_ns
    except OSError:
        return {scientist: "unknown" for scientist in scientists}
    key = (DB_PATH, db_mtime, tuple(adjectives), tuple(scientists))
    now = time.monotonic()
    with _SPAWN_STATUS_LOCK:
        if (_SPAWN_STATUS_CACHE["key"] == key
                and now - _SPAWN_STATUS_CACHE["ts"] < _SPAWN_STATUS_TTL):
            return dict(_SPAWN_STATUS_CACHE["data"])
    try:
        with _db() as con:
            occupied = {
                _agent_name_comparison_key(row[0])
                for row in con.execute("SELECT name FROM agents")
                if isinstance(row[0], str)
            }
    except sqlite3.Error:
        statuses = {scientist: "unknown" for scientist in scientists}
    else:
        statuses = {
            scientist: (
                "available"
                if any(
                    _agent_name_comparison_key(
                        f"{adjective}-{scientist}") not in occupied
                    for adjective in adjectives
                )
                else "occupied"
            )
            for scientist in scientists
        }
    with _SPAWN_STATUS_LOCK:
        _SPAWN_STATUS_CACHE.update(ts=now, key=key, data=statuses)
    return dict(statuses)


def _standard_catalog_module():
    # provider_server loads this core by file with no package, even when the
    # dashboard package is available. Try that root before direct-script mode.
    try:
        from dashboard import managed_catalog
    except ModuleNotFoundError as error:
        if error.name not in ('dashboard', 'dashboard.managed_catalog'):
            raise
        import managed_catalog
    return managed_catalog


def _spawn_catalog_providers():
    # Share launcher configuration checks and the I5 capability evidence.
    return _standard_catalog_module().standard_catalog(
        os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"),
        mode="legacy")


def _spawn_harness_setup_hint(harness, reason):
    if reason == "auto_review_unavailable":
        return "The pinned Auto review package is unavailable. Repair the managed dsh runtime."
    if reason in ("runtime_not_prepared", "plain_generation_required", "runtime_version_mismatch",
                  "thin_config_unavailable", "harness_not_enabled"):
        return (f"{harness} runtime is unavailable. "
                "See https://github.com/gyroid-eth/orrery/blob/master/docs/native-setup.md")
    return None



def _native_browser_directories(dirs):
    """Which preset folders can copy Chrome DevTools into a native child."""
    selection = _child_tools_module()
    spec = {'base': 'mail-only', 'tools': {'mcp': ['chrome-devtools']}}
    settings = _env_path("AGENTSTACK_CLAUDE_JSON", "~/.claude.json")
    codex_config = selection.native_codex_config(resume=_child_resume_module())
    available = []
    for directory in dirs:
        if _resolve_spawn_directory(directory) is None:
            continue
        try:
            selection.native_plan(spec, cwd=os.path.expanduser(directory), claude_json=settings,
                                  codex_config=codex_config)
        except selection.ToolsError:
            continue
        available.append(directory)
    return available


BROWSER_PREFS_PATH = Path(RUNTIME_DIR) / "browser-prefs.json"
_BROWSER_PREFS_LOCK = threading.Lock()
_BROWSER_PROFILES_CACHE: tuple[float, list, str] = (0.0, [], "")
_BROWSER_PROFILE_ID = re.compile(r"[^,\"'\\\x00-\x1f]{1,64}")


def _browser_profile_entry(value):
    if not isinstance(value, dict):
        return None
    profile_id, name = value.get("id"), value.get("name")
    if not isinstance(profile_id, str) or not _BROWSER_PROFILE_ID.fullmatch(profile_id):
        return None
    return {"id": profile_id, "name": name if isinstance(name, str) and name else profile_id}


def _valid_personal_browser(value):
    return isinstance(value, str) and value in chrome_readiness.PERSONAL_BROWSERS


def _browser_prefs():
    """Load the private browser settings, with Chrome as the legacy default."""
    try:
        info = BROWSER_PREFS_PATH.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077):
            raise OSError("unsafe browser prefs")
        raw = json.loads(BROWSER_PREFS_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    public = _browser_profile_entry(raw.get("public_profile"))
    logins = []
    raw_logins = raw.get("login_profiles")
    for value in raw_logins if isinstance(raw_logins, list) else []:
        entry = _browser_profile_entry(value)
        if entry and entry not in logins:
            logins.append(entry)
    browser = raw.get("personal_browser")
    return {"personal_browser": browser if _valid_personal_browser(browser) else "chrome",
            "public_profile": public, "login_profiles": logins[:8]}


def _save_browser_prefs(public, logins, personal_browser="chrome"):
    data = {"version": 3, "personal_browser": personal_browser,
            "public_profile": public, "login_profiles": logins[:8]}
    BROWSER_PREFS_PATH.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".browser-prefs-", dir=BROWSER_PREFS_PATH.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, BROWSER_PREFS_PATH)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return data


def _patch_browser_prefs(body):
    fields = {"personal_browser", "public_profile", "login_profiles"}
    if not body or set(body) - fields:
        return 400, {"ok": False, "error": "invalid_browser_prefs"}
    if "personal_browser" in body and not _valid_personal_browser(body["personal_browser"]):
        return 400, {"ok": False, "error": "invalid_personal_browser"}

    with _BROWSER_PREFS_LOCK:
        merged = {**_browser_prefs(), **body}
        if {"public_profile", "login_profiles"} & body.keys():
            public = merged["public_profile"]
            raw_logins = merged["login_profiles"]
            raw_logins = [] if raw_logins is None else raw_logins
            logins = ([_browser_profile_entry(value) for value in raw_logins]
                      if isinstance(raw_logins, list) else None)
            if (public is not None and _browser_profile_entry(public) is None
                    or logins is None or any(entry is None for entry in logins)):
                return 400, {"ok": False, "error": "invalid_browser_profile"}
            public = _browser_profile_entry(public)
            login_ids = {entry["id"] for entry in logins}
            if len(login_ids) != len(logins):
                return 400, {"ok": False, "error": "invalid_browser_profile"}
            if public and public["id"] in login_ids:
                return 400, {"ok": False, "error": "profile_in_both_lists"}
            known = {entry["id"] for entry in _browser_profiles_cached(refresh=True)}
            if not known:
                return 409, {"ok": False, "error": "ego_not_running"}
            if login_ids - known or (public and public["id"] not in known):
                return 400, {"ok": False, "error": "ego_profile_missing"}
            merged.update(public_profile=public, login_profiles=logins)
        saved = _save_browser_prefs(
            merged["public_profile"], merged["login_profiles"], merged["personal_browser"])
    return 200, {"ok": True, **saved}


def _browser_profiles_cached(*, refresh=False):
    global _BROWSER_PROFILES_CACHE
    now = time.time()
    if not refresh and now - _BROWSER_PROFILES_CACHE[0] < 60:
        return _BROWSER_PROFILES_CACHE[1]
    tools = _child_tools_module()
    if tools.ego_state().get("state") != "ready":
        _BROWSER_PROFILES_CACHE = (now, [], "")
        return []
    state = ""
    try:
        profiles = tools.browser_profiles(strict=True)
    except tools.EgoError as exc:
        profiles, state = [], exc.state
    _BROWSER_PROFILES_CACHE = (now, profiles, state)
    return profiles


def _browser_ego_state(*, profile_status=False):
    tools = _child_tools_module()
    state = tools.ego_state()
    if profile_status and state["state"] == "ready" and _BROWSER_PROFILES_CACHE[2]:
        state["state"] = _BROWSER_PROFILES_CACHE[2]
    return {**state, "reason": tools.ego_reason(state["state"])}


_PERSONAL_BROWSER_HARNESSES = ("codex", "dsh", "hermes", "antigravity")
_PERSONAL_BROWSER_CACHE_TTL = 15.0
_PERSONAL_BROWSER_CACHE: dict[tuple[bool, object], tuple[float, tuple[str, bool]]] = {}
_MANAGED_BROWSER_CACHE = {}
_PERSONAL_BROWSER_CACHE_LOCK = threading.Lock()


def _reset_personal_browser_cache():
    with _PERSONAL_BROWSER_CACHE_LOCK:
        _PERSONAL_BROWSER_CACHE.clear()
        _MANAGED_BROWSER_CACHE.clear()


def _browser_probe(cache, key, probe, allow_cached, unknown):
    if not allow_cached:
        result = probe()
        with _PERSONAL_BROWSER_CACHE_LOCK:
            cache[key] = (time.monotonic(), result)
        return result

    def refresh():
        try:
            result = probe()
        except Exception:
            result = unknown
        with _PERSONAL_BROWSER_CACHE_LOCK:
            # A synchronous check or reset supersedes this display poll.
            if cache.get(key) is pending:
                cache[key] = (time.monotonic(), result)

    with _PERSONAL_BROWSER_CACHE_LOCK:
        hit = cache.get(key)
        if hit and time.monotonic() - hit[0] < _PERSONAL_BROWSER_CACHE_TTL:
            return hit[1]
        pending = (time.monotonic() + 45, hit[1] if hit else unknown)
        threading.Thread(target=refresh, daemon=True).start()
        cache[key] = pending
        return pending[1]


def _personal_browser_readiness(wsl, *, allow_cached):
    probe = chrome_readiness.personal_browser_reason
    return _browser_probe(_PERSONAL_BROWSER_CACHE, (wsl, probe), lambda: probe(wsl=wsl),
                          allow_cached, ("Browser readiness unknown", True))


def _managed_personal_status(browser, *, allow_cached):
    wsl = _is_wsl()
    probe = chrome_readiness.personal_browser_status
    return _browser_probe(_MANAGED_BROWSER_CACHE, (wsl, browser, probe), lambda: probe(browser, wsl=wsl),
                          allow_cached, {"state": "unknown", "reason": "Browser readiness unknown", "unavailable": True})


def _managed_personal_browser_supported():
    return sys.platform == "darwin" or _is_wsl()


def _managed_personal_catalog(browser, tools, modes, config=None, *, allow_cached=True, readiness=None):
    if not _managed_personal_browser_supported():
        return None
    wsl = _is_wsl()
    choices = chrome_readiness.verified_browser_choices(wsl=wsl)
    if browser in {choice["id"] for choice in choices}:
        status = readiness if readiness is not None else _managed_personal_status(browser, allow_cached=allow_cached)
        if not status["unavailable"]:
            try:
                tools._windows_browser_npx() if wsl else tools._browser_npx()
            except tools.ToolsError:
                reason = ("My Browser needs Windows Node.js with npm." if wsl
                          else "My Browser needs Node.js with npm.")
                status = {"state": "unknown", "reason": reason, "unavailable": True}
    else:
        status = {"state": "unknown", "reason": "Choose a browser verified on this OS in Settings.",
                  "unavailable": True}
    statuses = {key: status for key in ("claude-code", *_PERSONAL_BROWSER_HARNESSES)
                if key != "antigravity" or modes.get(key)}
    if not status["unavailable"] and config:
        try:
            tools.check_managed_browser_config(config)
        except tools.ToolsError as error:
            for key in ("codex", "dsh", "hermes"):
                statuses[key] = {"state": "unknown", "reason": str(error), "unavailable": True}
    return {"id": browser, "choices": choices, "status_by_harness": statuses}


def _check_managed_personal_browser(browser, *, match_preferences=True):
    changed = "My Browser changed in Settings. Refresh and review the browser before launching."
    if match_preferences and browser != _browser_prefs()["personal_browser"]:
        raise ValueError(changed)
    wsl = _is_wsl()
    if (not _managed_personal_browser_supported() or
            browser not in {choice["id"] for choice in chrome_readiness.verified_browser_choices(wsl=wsl)}):
        raise ValueError("This My Browser choice has not been verified on this OS.")
    status = _managed_personal_status(browser, allow_cached=False)
    if match_preferences and browser != _browser_prefs()["personal_browser"]:
        raise ValueError(changed)
    if status["unavailable"]:
        raise ValueError(status["reason"])
    return status


def _ego_launch_sandboxes(*, standalone, dsh_approval_mode=None, install_home=None):
    child_sandbox = (codex_models.read_launcher_setting("AGENTSTACK_CHILD_SANDBOX", install_home=install_home) or "off"
                     if install_home else _child_sandbox_mode())
    configured_approval = codex_models.read_launcher_setting(
        "AGENTSTACK_DSH_APPROVAL_MODE", install_home=install_home or os.path.dirname(HERE))
    dsh_approval_mode = _standard_catalog_module().CONNECTIONS['resolve_dsh_approval_mode'](
        dsh_approval_mode, configured=configured_approval)
    codex_sandbox = ("workspace-write" if child_sandbox != "off" else "danger-full-access")
    agy_sandbox = child_sandbox
    if standalone:
        install_home = install_home or os.path.dirname(HERE)
        configured = codex_models.read_launcher_setting("AGENTSTACK_CODEX_SANDBOX", install_home=install_home)
        codex_sandbox = "danger-full-access" if configured == "danger-full-access" else "workspace-write"
        if child_sandbox != "on":
            agy_sandbox = (codex_models.read_launcher_setting(
                "AGENTSTACK_GEMINI_STANDALONE_SANDBOX", install_home=install_home) or "inherit")
    return {
        "claude-code": child_sandbox,
        "codex": codex_sandbox,
        **_standard_catalog_module().ego_native_sandboxes(
            standalone=standalone, child_sandbox=child_sandbox, dsh_approval_mode=dsh_approval_mode),
        "antigravity": agy_sandbox,
    }


def _spawn_browser_catalog():
    tools = _child_tools_module()
    config = tools.native_codex_config(resume=_child_resume_module())
    unavailable = {}
    temporary = {}
    # The shared New agent catalog includes standalone launches, as used by Mobile.
    wsl = tools.ego_on_wsl()
    legacy = True
    launch_modes = tools.launch_browser_modes
    temporary_options = {"temporary_info": temporary}
    # A dashboard-only update can keep the previous hooks' signature.
    try:
        inspect.signature(launch_modes).bind_partial(**temporary_options)
    except (TypeError, ValueError):
        temporary_options = {}
    modes = launch_modes(
        config, unavailable=unavailable, legacy_new_spawn=legacy,
        standalone=True, ego_sandboxes=_ego_launch_sandboxes(standalone=True) if wsl else None,
        **temporary_options)
    ego = _browser_ego_state()
    ego_catalog = {"state": ego["state"], "platform": sys.platform, "reason": ego["reason"]}
    if wsl:
        ego_catalog["harness_reasons"] = unavailable.get("ego", {}).get("harness_reasons", {})
        ego_catalog["parented_harness_reasons"] = {
            key: reason for key, sandbox in _ego_launch_sandboxes(standalone=False).items()
            if (reason := tools.ego_harness_reason(key, legacy_new_spawn=legacy, sandbox=sandbox)
                or ego["reason"])
        }
        ego_catalog["dsh_full_access_reason"] = (
            tools.ego_harness_reason("dsh", legacy_new_spawn=legacy, sandbox="danger-full-access") or ego["reason"])
        # The Hermes permission select changes the terminal backend, so the
        # parented reason alone is not enough.  These two fields let the
        # picker apply the same parented-and-local rule as harness_child.
        ego_catalog["hermes_workspace_reason"] = (
            tools.ego_harness_reason("hermes", legacy_new_spawn=legacy, sandbox="inherit") or ego["reason"])
        ego_catalog["hermes_full_access_reason"] = (
            tools.ego_harness_reason("hermes", legacy_new_spawn=legacy, sandbox="local") or ego["reason"])
    if wsl and ego["state"] == "ready":
        ego_catalog["reason"] = (unavailable.get("ego", {}).get("reason") or
                                 "On WSL2, ego lite uses a private Windows shim for supported launches.")
    prefs = _browser_prefs()
    browser = prefs.get("personal_browser", "chrome")
    catalog = {"browser_modes": modes,
               "dsh_approval_default": _ego_launch_sandboxes(standalone=True)["dsh"],
               "browser": {"ego": ego_catalog,
                           **({"temporary": unavailable["temporary"]} if "temporary" in unavailable else {}),
                           **({"harness_reasons": {"antigravity": unavailable["antigravity"]}}
                              if "antigravity" in unavailable else {}),
                           "public_profile": prefs["public_profile"],
                           "login_profiles": prefs["login_profiles"],
                           "login_profile_count": len(prefs["login_profiles"])}}
    if name := temporary.get("name"):
        catalog["browser"]["temporary_browser_name"] = name
    if reason := temporary.get("override_reason"):
        catalog["browser"].setdefault("temporary", {})["override_reason"] = reason
    # Share the probe result before either consumer applies its own MCP policy.
    chrome_probe = (_managed_personal_status(browser, allow_cached=False)
                    if browser == "chrome" and _is_wsl() and _managed_personal_browser_supported() else None)
    if personal := _managed_personal_catalog(
            browser, tools, modes, config, allow_cached=False, readiness=chrome_probe):
        catalog["browser"]["personal"] = personal
    harnesses = {key for key in _PERSONAL_BROWSER_HARNESSES if "personal" in modes.get(key, ())}
    legacy_readiness = (chrome_readiness.legacy_chrome_reason(chrome_probe["state"], wsl=True)
                        if chrome_probe is not None else None)
    if status := _personal_browser_status(harnesses, tools, config, readiness=legacy_readiness):
        catalog["personal_browser_status"] = status
    return catalog


def _personal_browser_status(harnesses, tools, config, *, allow_cached=False, readiness=None):
    wsl = _is_wsl()
    if sys.platform != "darwin" and not wsl:
        return {}
    # Claude uses its extension. An explicit Codex channel may target a
    # different Chrome installation than the default-profile probe.
    if "codex" in harnesses:
        custom = tools._native_codex_browser(config, explicit=True)
        if custom and any(arg.split("=", 1)[0] == "--channel" for arg in custom[1].get("args", ())):
            harnesses = harnesses - {"codex"}
    if not harnesses:
        return {}
    if readiness is None:
        readiness = _personal_browser_readiness(wsl, allow_cached=allow_cached)
    reason, unavailable = readiness
    return {key: {"reason": reason, "unavailable": unavailable} for key in sorted(harnesses)} if reason else {}


def _permission_browser_catalog():
    """Browser modes and readiness for new choices on an existing session."""
    tools = _child_tools_module()
    config = tools.native_codex_config(resume=_child_resume_module())
    unavailable = {}
    resume = tools.ego_on_wsl()
    modes = tools.launch_browser_modes(
        config, unavailable=unavailable, legacy_new_spawn=False, managed_resume=resume,
        # Keep app readiness shared. A saved Hermes policy can override either child default.
        ego_sandboxes={**_ego_launch_sandboxes(standalone=False), "hermes": "local"} if resume else None)
    personal = _managed_personal_catalog(_browser_prefs()["personal_browser"], tools, modes, config)
    if personal:
        return modes, unavailable, personal["status_by_harness"]
    harnesses = {key for key in _PERSONAL_BROWSER_HARNESSES
                 if "personal" in modes.get(key, ())}
    return modes, unavailable, _personal_browser_status(
        harnesses, tools, config, allow_cached=True)


def _browser_control_options(browser_kind, modes, unavailable, personal_status, *, standalone=False,
                             hermes_permission=None):
    """Keep an unavailable personal browser out of the card's options."""
    options = tuple((modes or {}).get(browser_kind, ("off",)))
    reasons = dict(unavailable or {})
    ego = reasons.get("ego")
    if ego and "harness_reasons" in ego:
        reasons["ego"] = {"reason": ego["harness_reasons"].get(browser_kind, ego["reason"])}
    if "ego" in options and (browser_kind == "hermes" or standalone and browser_kind == "antigravity"):
        tools = _child_tools_module()
        if tools.ego_on_wsl():
            if browser_kind == "hermes" and not standalone:
                sandbox = {"workspace-write": "inherit", "danger-full-access": "local"}.get(hermes_permission)
                if sandbox is None:
                    sandbox = "inherit" if _child_sandbox_mode() == "on" else "local"
            else:
                sandbox = _ego_launch_sandboxes(standalone=True)[browser_kind]
            reason = tools.ego_harness_reason(browser_kind, sandbox=sandbox, standalone=standalone,
                                              managed_resume=True)
            if reason:
                options = tuple(mode for mode in options if mode != "ego")
                reasons["ego"] = {"reason": reason}
    status = (personal_status or {}).get(browser_kind)
    if status and "state" in status:
        if status["unavailable"]:
            options = tuple(option for option in options if option != "personal")
            reasons["personal"] = status["reason"]
        elif status["state"] in {"ready", "approval"} and "personal" not in options:
            options += ("personal",)
    elif (status and "personal" in options and status.get("reason")
          and status["reason"] != chrome_readiness.APPROVAL_REASON):
        options = tuple(option for option in options if option != "personal")
        reasons["personal"] = status["reason"]
    return options, reasons


def _spawn_computer_catalog():
    if _is_wsl():
        reason = _screen_http().wsl_computer_use_reason(_env_path("AGENTSTACK_HOME", "~/.agentstack"), HOOKS_DIR)
        return {"computer_use": not reason, "computer_use_transport": "orrery-screen",
                "computer_modes": ["off"] if reason else ["off", "view", "control"],
                **({"computer_use_reason": reason} if reason else {})}
    if sys.platform == "darwin":
        return {"computer_use": True, "computer_modes": ["off", "view", "control"]}
    return {"computer_use": False,
            "computer_use_reason": "Computer use is unavailable in this launch mode."}


def _spawn_picker_fields(has_native: bool) -> dict:
    """Name vocabulary, directory presets and tool choices for the full picker."""
    if sys.platform == "win32":
        from scripts.windows.spawn_catalog import UNAVAILABLE, load_vocabulary
        scientists, adjectives = load_vocabulary(SPAWN_SCIENTISTS_SCRIPT)
        statuses = _spawn_scientist_statuses(adjectives, scientists)
        return {
            "unavailable": UNAVAILABLE,
            "names": [{"name": name, "portrait": bool(_portrait_file(name, False)),
                       "status": statuses.get(name, "unknown")} for name in scientists],
            "adjectives": adjectives,
            "naming": "adjective-scientist",
        }
    try:
        output = subprocess.run(
            ["bash", "-c", 'source "$1" && ags_adjective_list && printf "\\036" && ags_scientist_list', "spawn-names", SPAWN_SCIENTISTS_SCRIPT],
            capture_output=True, text=True, timeout=3, check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"scientist vocabulary unavailable: {e}") from e
    adjective_text, _, scientist_text = output.partition("\x1e")
    adjectives = [line.strip() for line in adjective_text.splitlines() if line.strip()]
    scientists = [line.strip() for line in scientist_text.splitlines() if line.strip()]
    statuses = _spawn_scientist_statuses(adjectives, scientists)
    # Keep ~ symbolic for the catalog. The launcher expands it when needed.
    # The legacy fallback starts in the project, with home as a second chip.
    dirs = _spawn_directory_presets() or [d for d in (PROJECT_KEY, "~") if d]
    return {
        **_spawn_computer_catalog(),
        "names": [{"name": name, "portrait": bool(_portrait_file(name, False)),
                   "status": statuses.get(name, "unknown")} for name in scientists],
        "adjectives": adjectives,
        "naming": "adjective-scientist",
        "dirs": dirs,
        "native_browser_dirs": _native_browser_directories(dirs) if has_native else [],
        "supports_browser_off": True,
        "supports_hermes_permission": True,
        "supports_efficient_file_io": True,
        **_spawn_browser_catalog(),
    }


def spawn_names_payload(*, models_only=False) -> dict:
    if sys.platform == "win32":
        return _spawn_picker_fields(False)
    claude_catalog = _claude_catalog()
    # Check the last child-shell path or the native installer's usual location.
    claude_available = bool(shutil.which(claude_models_mod.child_cli_path()) or
                            shutil.which(os.path.expanduser("~/.local/bin/claude")))
    claude_models = list(claude_catalog.models)
    claude_default = _claude_default_model(claude_models)
    local_catalog = _standard_catalog_module().discover_catalog(_spawn_catalog_providers(),
        os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"), mode="legacy")
    return {
        **({} if models_only else _spawn_picker_fields(bool(local_catalog))),
        "api": API_GENERATION,
        "models": list(claude_models),
        "default_model": claude_default,
        "providers": [
            {"id": "claude", "label": "Claude", "program": "claude-code", "models": list(claude_models), "default_model": claude_default,
             "harnesses": [{"id": "claude-code", "label": "Claude Code", "available": claude_available,
                            "default": claude_available, "reason": None if claude_available else "runtime_not_prepared"}],
             "efforts": list(claude_models_mod.EFFORT_LEVELS), "effort_default": "",
             "model_efforts": {m: list(claude_models_mod.effort_policy(m)[0]) for m in claude_models},
             "model_effort_defaults": {m: claude_models_mod.effort_policy(m)[1] for m in claude_models},
             "model_source": claude_catalog.source, "model_error": claude_catalog.error,
             "overflow_models": [m for m in claude_catalog.overflow if m != claude_default]},
            codex_models.provider_catalog(),
        ] + local_catalog,
    }


def _mcp_bearer() -> str:
    """ORRERY Mail .env から HTTP_BEARER_TOKEN を読む。空なら ''。"""
    if not os.path.exists(MAIL_ENV_PATH):
        return ""
    try:
        with open(MAIL_ENV_PATH, encoding="utf-8") as f:
            for line in f:
                ln = line.strip()
                if not ln or ln.startswith("#"):
                    continue
                if ln.startswith("HTTP_BEARER_TOKEN"):
                    _, _, v = ln.partition("=")
                    return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _legacy_mail_bearer_enabled() -> bool:
    """Select the legacy transport credential without changing its default."""
    if MAIL_HTTP_BEARER_MODE == "enabled":
        return True
    if MAIL_HTTP_BEARER_MODE == "disabled":
        return False
    if MAIL_HTTP_BEARER_MODE == "auto":
        return True
    raise ValueError(
        "AGENTSTACK_MAIL_HTTP_BEARER_MODE must be auto, enabled, or disabled"
    )


def _mcp_jsonrpc(method: str, params: dict, timeout: int = 15) -> dict:
    """Send one selected-authority MCP request and normalize its envelope."""
    try:
        bearer_enabled = _legacy_mail_bearer_enabled()
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    token = _mcp_bearer() if bearer_enabled else ""
    if bearer_enabled and not token:
        return {"ok": False, "error": "HTTP_BEARER_TOKEN missing from ORRERY Mail env"}
    payload = json.dumps({
        # MCP servers may cache/replay duplicate JSON-RPC ids.  A fixed id made
        # sequential register/send calls consume an unrelated prior response.
        "jsonrpc": "2.0", "id": secrets.token_hex(8), "method": method,
        "params": params,
    }).encode()
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        MCP_HTTP_URL, data=payload,
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    for line in raw.splitlines():
        if line.startswith("data:"):
            raw = line[5:].strip()
            break
    try:
        body = json.loads(raw)
    except ValueError as e:
        return {"ok": False, "error": f"invalid JSON-RPC response: {e}"}
    if isinstance(body, dict) and body.get("error"):
        error = body["error"]
        # Protocol dispatch/argument failures precede execution. Internal
        # errors (-32603, server-defined codes) can follow a committed send.
        rejected = isinstance(error, dict) and error.get("code") in (-32600, -32601, -32602)
        return {"ok": False, "error": str(error), "rejected": rejected}
    if not isinstance(body, dict) or "result" not in body:
        return {"ok": False, "error": "JSON-RPC response has no result"}
    return {"ok": True, "result": body["result"]}


_MCP_TOOL_PARAMETER_CACHE: dict[tuple[str, str], set[str]] = {}


def _mcp_tool_parameters(tool: str, *, refresh: bool = False) -> set[str] | None:
    """Read the live tool schema so strict and lenient servers both work."""
    key = (MCP_HTTP_URL, tool)
    if not refresh and key in _MCP_TOOL_PARAMETER_CACHE:
        return _MCP_TOOL_PARAMETER_CACHE[key]
    listing = _mcp_jsonrpc("tools/list", {})
    if not listing["ok"]:
        return None
    result = listing.get("result")
    if not isinstance(result, dict):
        return None
    for definition in result.get("tools") or []:
        if not isinstance(definition, dict) or definition.get("name") != tool:
            continue
        properties = (
            (definition.get("inputSchema") or {}).get("properties") or {}
        )
        allowed = set(properties)
        _MCP_TOOL_PARAMETER_CACHE[key] = allowed
        return allowed
    return None


def _mcp_send_rejected(method: str, text: str) -> bool:
    """Recognize only Mail refusals whose source precedes message creation."""
    if method != "send_message":
        return False
    text = text.removeprefix("Error calling tool 'send_message': ")
    # boundary.py: ToolArgumentBoundary rejects before invoking the tool.
    # app.py: send_message checks contact policy and sender_token before
    # _deliver_message/_create_message. These fixed messages are contracted
    # against real FastMCP responses in test_provider_stalls.py.
    # ToolExecutionError.error_type is not published on this legacy wire;
    # generic INVALID_ARGUMENT/ValueError, OS errors and isError alone say
    # nothing about commit timing and must remain delivery_unknown.
    return bool(
        re.fullmatch(r"Tool 'send_message' does not accept \d+ of the supplied argument\(s\); check the published schema", text)
        or re.match(r"Tool 'send_message' rejected its arguments: \d+ validation error\(s\)(?: |$)", text)
        or text == ("MIGRATION_REQUIRED: project_key is required in project mode. "
                    "Pass the shared project key from your managed instructions.")
        or text == "Recipient is not accepting messages."
        or text.startswith("Contact approval required for recipients: ")
        or re.fullmatch(r"Agent '[A-Za-z0-9_.-]+' is retired and no longer accepts new messages\. "
                       r"Use unretire_agent to restore it first\.", text)
        or re.fullmatch(r"Invalid argument value: sender_token does not match registered token for agent '[A-Za-z0-9]+'\. Check that all parameters have valid values\.", text)
    )


def _mcp_call(method: str, args: dict, timeout: int = 15, *, require_sender_token=False) -> dict:
    """Call one ORRERY Mail tool, shaping arguments to its advertised schema."""
    if _INSTANCE_SCOPE is not None and method != "health_check":
        health = _mcp_call("health_check", {}, timeout=timeout).get("data", {})
        if (not isinstance(health, dict) or health.get("status") != "ok" or health.get("scope_mode") != "instance"
                or health.get("server_instance_id") != _INSTANCE_SCOPE.mail_instance_id):
            return {"ok": False, "error": "Dashboard Mail instance scope mismatch",
                    "error_code": "mail_instance_scope_mismatch"}
        if args.get("project_key") == _INSTANCE_SCOPE.canonical_project_key:
            # The canonical storage key can also be an origin alias. A
            # Dashboard operation selected from the canonical DB uses the
            # whole instance, including agents registered since the cutover.
            args = {key: value for key, value in args.items() if key != "project_key"}
    allowed = _mcp_tool_parameters(method)
    if require_sender_token and (not args.get("sender_token") or not allowed or "sender_token" not in allowed):
        return {"ok": False, "error": "Mail sender authentication unavailable", "rejected": True}
    if (method == "register_agent" and "peer_parent" in args
            and (allowed is None or "peer_parent" not in allowed)):
        return {"ok": False, "error": "ORRERY Mail needs remote parent registration support"}
    if (method == "register_agent" and "existing_agent_id" in args
            and (allowed is None or "existing_agent_id" not in allowed)):
        # This recovery guard must never be silently dropped for an older Mail.
        return {"ok": False, "error": "ORRERY Mail needs existing-owner authentication support",
                "error_code": "existing_owner_authentication_unavailable"}
    if "resolution" in args and (not allowed or "resolution" not in allowed):
        return {"ok": False, "error": "sticker_reply_unavailable"}
    prepared = args if allowed is None else {
        key: value for key, value in args.items() if key in allowed
    }
    response = _mcp_jsonrpc(
        "tools/call", {"name": method, "arguments": prepared}, timeout
    )
    if not response["ok"]:
        return response
    result = response.get("result")
    if not isinstance(result, dict):
        return {"ok": False, "error": "unexpected tools/call result"}
    if result.get("isError"):
        text = " ".join(
            str(block.get("text", ""))
            for block in result.get("content") or []
            if isinstance(block, dict)
        ).strip()
        return {"ok": False, "error": text or "ORRERY Mail tool failed",
                "rejected": _mcp_send_rejected(method, text)}
    # Newer MCP servers expose the decoded payload in structuredContent.
    try:
        data = result.get("structuredContent")
        if not isinstance(data, dict):
            text = result["content"][0]["text"]
            try:
                data = json.loads(text)
            except ValueError:
                lowered = text.lower()
                if "error calling tool" in lowered or "validation error" in lowered:
                    return {"ok": False, "error": text.strip(),
                            "rejected": _mcp_send_rejected(method, text.strip())}
                data = {"text": text}
    except (KeyError, IndexError, TypeError, ValueError) as e:
        return {"ok": False, "error": f"unexpected response shape: {e}"}
    return {"ok": True, "data": data}


def _runtime_agent_token(agent_name: str) -> str:
    """Read one exact runtime owner-token file without following symlinks."""
    if not _valid(agent_name):
        return ""
    token_key = re.sub(r"[^A-Za-z0-9_.-]", "_", agent_name)
    path = os.path.join(RUNTIME_DIR, f"agent_token_{token_key}")
    flags = os.O_RDONLY
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags)
        with os.fdopen(fd, encoding="utf-8") as token_file:
            token = token_file.read(4097).strip()
    except OSError:
        return ""
    return token if token and len(token) <= 4096 else ""


def _spawn_parent_token_error(parent: str) -> str:
    config = _load_peer_snapshot_config() or {}
    labels = ", ".join(sorted(config.get("peers", {}))) or "none"
    return (f"parent registration token unavailable for '{parent}'. "
            f"For a parent on another machine, use name@peer (configured peer labels: {labels})")


def _verify_local_spawn_parent(parent: str, project_key: str) -> tuple[str, str]:
    token = _runtime_agent_token(parent)
    if not token:
        return "", _spawn_parent_token_error(parent)

    lookup = _mcp_call("whois", {
        "project_key": project_key, "agent_name": parent, "include_recent_commits": False,
    })
    profile = lookup.get("data")
    if (not lookup.get("ok") or not isinstance(profile, dict)
            or profile.get("name") != parent or type(profile.get("id")) is not int
            or profile["id"] <= 0 or type(profile.get("project_id")) is not int
            or not all(isinstance(profile.get(key), str) and profile[key].strip()
                       for key in ("program", "model"))):
        return "", f"parent registration could not be verified for '{parent}'"

    # existing_agent_id makes this an ownership check without registration or refresh.
    auth = _mcp_call("register_agent", {
        "project_key": project_key, "existing_agent_id": profile["id"], "name": parent,
        "program": profile["program"], "model": profile["model"],
        "registration_token": token,
    })
    owner = auth.get("data")
    if auth.get("error_code") == "existing_owner_authentication_unavailable":
        return "", "ORRERY Mail needs existing-owner authentication support to verify the parent"
    if (not auth.get("ok") or not isinstance(owner, dict) or owner.get("retired_at")
            or any(owner.get(key) != profile[key] for key in ("id", "name", "project_id", "program"))):
        return "", f"parent registration token could not be verified for '{parent}'"
    return token, ""


_SPAWN_LAUNCHES: dict[str, dict] = {}
_SPAWN_LAUNCHES_LOCK = threading.Lock()
_SPAWN_LAUNCH_RETENTION = 1800.0


def _recent_spawn_failures() -> dict:
    """Project only fixed text onto the matching registration's history row."""
    cutoff = time.time() - _SPAWN_LAUNCH_RETENTION
    with _SPAWN_LAUNCHES_LOCK:
        entries = list(_SPAWN_LAUNCHES.items())
    notices = {}
    for name, entry in entries:
        if entry["state"] != "failed" or entry["ts"] < cutoff:
            continue
        result = entry["result"]
        failure = spawn_failure.public(result["failure"])
        mail = result.get("parent_notice")
        summary = f"Launch failed [{failure['code']}] {failure['text']}"
        if mail == "unconfirmed":
            summary = "Parent Mail unconfirmed. " + summary
        notices[name, result.get("child_agent_id")] = entry["ts"], {
            "spawn_failure": failure, "parent_notice": mail, "live": summary,
        }
    return notices


def _notify_spawn_failure(project_key, child, token, parent, failure):
    """One attempt, including peer parents. Never forward launcher output."""
    cause = spawn_failure.public(failure)
    body = (f"Dashboard could not start {child}. [{cause['stage']}/{cause['code']}] "
            f"{cause['text']}")
    if cause["cleanup_incomplete"]:
        body += " Cleanup is unconfirmed. Check the child before retrying."
    try:
        reply = _mcp_call("send_message", {
            "project_key": project_key, "sender_name": child, "sender_token": token,
            "to": [f"@{parent}" if "@" in parent else parent], "wake": "to", "importance": "high",
            "format": "json",
            "subject": f"Launch failed: {child} [{cause['code']}]", "body_md": body,
        }, require_sender_token=True)
        data = reply.get("data")
        if (reply.get("ok") and isinstance(data, dict) and data.get("verified_sender") is True
                and type(data.get("count")) is int and data["count"] == 1
                and not data.get("errors") and not data.get("error")):
            return "sent"
    except Exception:
        pass  # A transport exception can include private arguments.
    logging.warning("Spawn failure Mail unconfirmed for child %s", child)
    return "unconfirmed"


def _spawn_launch_record(name: str, result: dict) -> dict:
    """Remember the outcome of an asynchronous launch for /api/spawn-status."""
    if result.get("pending"):
        state = "launching"
    elif result.get("ok"):
        state = "ready"
    else:
        state = "failed"
    now = time.time()
    with _SPAWN_LAUNCHES_LOCK:
        for stale in [k for k, v in _SPAWN_LAUNCHES.items()
                      if now - v["ts"] > _SPAWN_LAUNCH_RETENTION]:
            _SPAWN_LAUNCHES.pop(stale, None)
        previous = _SPAWN_LAUNCHES.get(name)
        if state == "failed" and "failure" not in result:
            provider = result.get("provider") or (previous or {}).get("result", {}).get("provider") or ""
            result = _spawn_failure_noted(name, provider, result)
        _SPAWN_LAUNCHES[name] = {
            "ts": now,
            "started": previous["started"] if previous and previous["state"] == "launching" else now,
            "state": state,
            "result": result,
        }
    if state != "launching":
        try:
            _wsl_anchor_settle(name)
        except Exception:
            logging.warning("Could not release WSL hold for %s", name)
    return result


def _spawn_failure_noted(name: str, provider: str, result: dict) -> dict:
    """Attach the public cause of a failed launch and log it once.

    ``failure`` holds only a fixed code, integers and flags (see
    dashboard/spawn_failure.py); the launcher's own text stays in ``error``
    and ``detail`` for the computer's screens and logs.
    """
    failure = spawn_failure.describe(result)
    logging.warning("%s", spawn_failure.log_line(name, provider, failure))
    return {**result, "failure": failure}


def _spawn_log_failure(log_path) -> dict:
    """The launcher's own ``[launch-failure]`` line, as a result field."""
    try:
        with open(log_path, "rb") as f:
            size = f.seek(0, os.SEEK_END)
            f.seek(max(0, size - (1 << 20)))
            text = f.read(1 << 20).decode("utf-8", errors="replace")
    except (OSError, TypeError):
        return {}
    fields = spawn_failure.from_log(text)
    return {"launch_failure": fields} if fields else {}


_SPAWN_REASON_PREFIX = "[spawn_child] reason: "
_SPAWN_LOG_LOCK = threading.Lock()


def _archive_spawn_log(log):
    """Append one completed launch to the existing dashboard history."""
    path = Path(log.name)
    log.close()
    try:
        with _SPAWN_LOG_LOCK, path.open("rb") as source, (path.parent / "spawn.log").open("ab") as history:
            shutil.copyfileobj(source, history)
        path.unlink()
    except OSError as exc:
        logging.warning("Could not archive launcher output at %s: %s", path, exc)


def _spawn_log_tail_and_reason(log_path) -> tuple[str, str]:
    """The current launch's tail and first applicable cause line.

    spawn_child.sh writes "[spawn_child] reason: ..." when it stops on
    something only the user can resolve (Claude Code's first-run setup, its
    Chrome question). That line becomes the launch error the cockpit shows;
    without it the user saw only an exit status.
    """
    try:
        with open(log_path, "rb") as f:
            text = f.read().decode("utf-8", errors="replace")
    except OSError:
        return "", ""
    reason = ""
    # Explicit readiness failures outrank rejected candidates that the launcher
    # may have successfully replaced. Within each class keep the first cause.
    lines = text.splitlines()
    for line in lines:
        if line.startswith(_SPAWN_REASON_PREFIX):
            reason = line[len(_SPAWN_REASON_PREFIX):].strip()
            break
    if not reason:
        error = next((line.strip() for line in lines if line.startswith("Error:")), "")
        reason = error
        # A discarded candidate is relevant only when resolution exhausted
        # every candidate. If a replacement CLI later fails, show that error.
        if error.startswith("Error: no usable Codex CLI found"):
            candidates = [line.strip() for line in lines
                          if line.startswith("note: skipping ")]
            if candidates:
                budget = max(0, 500 - len("; " + error))
                reason = "; ".join(candidates)
                if len(reason) > budget:
                    visible = []
                    for index, candidate in enumerate(candidates):
                        remaining = len(candidates) - index - 1
                        suffix = f"; (+{remaining} more skipped candidates)" if remaining else ""
                        joined = "; ".join([*visible, candidate])
                        if len(joined + suffix) > budget:
                            remaining += 1
                            suffix = f"; (+{remaining} more skipped candidates)"
                            if not visible:
                                # Even one candidate may contain a very long path.
                                remaining -= 1
                                suffix = f"; (+{remaining} more skipped candidates)" if remaining else ""
                                visible = [candidate[:max(0, budget - len(suffix) - 1)] + "…"]
                            reason = "; ".join(visible) + suffix
                            break
                        visible.append(candidate)
                    else:
                        reason = "; ".join(visible)
                reason = f"{reason}; {error}" if budget and len(reason) <= budget else error
    if not reason:
        reason = next((line.strip() for line in lines if line.startswith("agentstack: ")), "")
    return text[-1000:], reason[:500]


def spawn_launch_status(name: str) -> dict:
    with _SPAWN_LAUNCHES_LOCK:
        entry = _SPAWN_LAUNCHES.get(name)
    if entry is None:
        return {"ok": False, "error": "no launch recorded for this name"}
    result = entry["result"]
    return {
        "ok": True,
        "name": name,
        "state": entry["state"],
        "age": round(time.time() - entry["started"], 1),
        "error": result.get("error"),
        "detail": result.get("detail"),
        **({"failure": result["failure"]} if result.get("failure") else {}),
        "result": result if entry["state"] != "launching" else None,
        **({"phase": result["phase"]} if result.get("phase") else {}),
    }


def spawn_launch_statuses() -> dict:
    return {"ok": True, "launches": {name: spawn_launch_status(name) for name in list(_SPAWN_LAUNCHES)}}


@dataclass(frozen=True)
class SpawnLaunchSpec:
    """Resolved launch contract for one NEW AGENT child.

    Only trusted Python code builds a spec: ``do_spawn`` for the built-in
    Claude/Codex providers, and optional provider extensions loaded by
    ``provider_server.py``.  A ``/api/spawn`` payload never supplies one, so it
    cannot choose the launcher, registered program, provider identity, or
    launcher environment.  Every launch carries its own spec, so concurrent
    spawns never share or temporarily rewrite module-level launcher state.
    """

    provider: str
    program: str
    model: str
    script: str
    effort: str = ""
    # Launcher flags placed after --standalone and before --model.
    provider_args: tuple[str, ...] = ()
    effort_arg: bool = False
    standalone_supported: bool = True
    worktree_required: bool = False
    # False when the launcher delivers the canonical task itself.
    task_mail: bool = True
    launcher_env: tuple[tuple[str, str], ...] = ()
    # Launcher-only handoff files, removed once the launcher has exited.
    handoff_paths: tuple[str, ...] = ()
    # Deliver a readiness timeout to the launcher's whole process group.  Such
    # a launcher owns its TERM/EXIT cleanup (reservations, registration,
    # worktree, branch), so it is given the cleanup grace below.
    signal_process_group: bool = False
    # Seconds a signalled launcher may spend exiting before SIGKILL.  None
    # selects the canonical grace for this kind of launcher.
    termination_grace: float | None = None
    model_note: str = ""

    def __post_init__(self) -> None:
        grace = self.termination_grace
        if grace is not None and (
                isinstance(grace, bool) or not isinstance(grace, (int, float))
                or not math.isfinite(grace) or grace <= 0):
            raise ValueError("termination_grace must be a positive number of seconds")


# How long a launcher may take to report readiness before it is signalled.
_SPAWN_READINESS_TIMEOUT_SECONDS = 120
# A checkout can spend minutes materializing a large tree before a CLI starts.
_SPAWN_WORKTREE_TIMEOUT_SECONDS = 900
_SPAWN_PHASE_POLL_SECONDS = 0.25
# Canonical Claude/Codex launchers have no cleanup of their own: TERM, then
# KILL shortly after.
_SPAWN_TERMINATE_GRACE_SECONDS = 5.0
# A launcher that owns cleanup releases and retires over ORRERY Mail and
# removes a git worktree before it exits.  Each of those calls is itself
# time-bounded, so allow their sum instead of killing the cleanup midway.
_SPAWN_CLEANUP_GRACE_SECONDS = 150.0
# After SIGKILL, only reap; nothing is left to finish.
_SPAWN_KILL_REAP_SECONDS = 5.0
# A final shared cleanup is separately bounded after failed startup.
_SPAWN_FAILURE_CLEANUP_SECONDS = 30.0
# The page's wait for an asynchronous verdict: never shorter than the 140s it
# has always used; current servers advertise their larger cleanup budget.
_SPAWN_DEFAULT_WATCH_SECONDS = 140
# Covers the page's 2s poll, the tmux probes and the credential checks that run
# after the launcher is reaped but before the verdict is recorded.
_SPAWN_WATCH_MARGIN_SECONDS = 10.0
# Longest registration token read back from a runtime credential file.
_AGENT_TOKEN_MAX_CHARS = 4096


def _spawn_termination_grace(spec: SpawnLaunchSpec) -> float:
    if spec.termination_grace is not None:
        return float(spec.termination_grace)
    if spec.signal_process_group:
        return _SPAWN_CLEANUP_GRACE_SECONDS
    return _SPAWN_TERMINATE_GRACE_SECONDS


def _spawn_verdict_deadline_seconds(spec: SpawnLaunchSpec, *, worktree: bool = False) -> int:
    """Seconds the page should wait for an asynchronous launch verdict.

    Derived only from server constants and the trusted spec: readiness timeout,
    then the full termination grace, the post-SIGKILL reap and the final
    shared cleanup. A spawn payload has no say in it.
    """
    worst = (_SPAWN_READINESS_TIMEOUT_SECONDS + _spawn_termination_grace(spec)
             + _SPAWN_KILL_REAP_SECONDS + _SPAWN_FAILURE_CLEANUP_SECONDS
             + _SPAWN_WATCH_MARGIN_SECONDS)
    if worktree:
        worst += _SPAWN_WORKTREE_TIMEOUT_SECONDS + _SPAWN_READINESS_TIMEOUT_SECONDS
    return max(_SPAWN_DEFAULT_WATCH_SECONDS, math.ceil(worst))


def _wait_spawn_with_checkout(proc, phase_file: Path, set_phase):
    """Pause CLI readiness while git is checking out the worktree."""
    stage = None
    deadline = time.monotonic() + _SPAWN_READINESS_TIMEOUT_SECONDS

    def observe():
        nonlocal stage, deadline
        try:
            observed = phase_file.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return
        if ((observed == "checkout" and stage is None)
                or (observed == "startup" and stage != "startup")):
            stage = observed
            seconds = (_SPAWN_WORKTREE_TIMEOUT_SECONDS if stage == "checkout"
                       else _SPAWN_READINESS_TIMEOUT_SECONDS)
            deadline = time.monotonic() + seconds
            set_phase(stage)

    while True:
        observe()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired("spawn launcher", 0)
        try:
            code = proc.wait(timeout=min(remaining, _SPAWN_PHASE_POLL_SECONDS))
        except subprocess.TimeoutExpired:
            continue
        observe()
        return code


# Credential states that are a copy interrupted midway (or never started) and
# may therefore be replaced by the complete token.
_SPAWN_CREDENTIAL_REPLACEABLE = ("missing", "empty", "partial")
_SPAWN_CREDENTIAL_STATE_TEXT = {
    "missing": "missing",
    "empty": "empty",
    "partial": "a partial copy",
    "foreign": "holding a different value",
    "oversized": "oversized",
    "not-regular": "not a regular file",
    "not-owned": "owned by another user",
    "unreadable": "unreadable",
}


def _spawn_credential_state(path: str, expected: str) -> str:
    """Classify one spawn credential file without following symlinks.

    ``complete`` only for a regular file owned by this user whose whole content
    is the registered token.  An empty file or a prefix of the token is a copy
    that was interrupted; any other content was not written from this launch's
    token and is never treated as usable or replaceable.
    """
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "not-regular"
    if info.st_uid != os.getuid():
        return "not-owned"
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return "missing"
    except OSError:
        return "unreadable"
    with os.fdopen(fd, "rb") as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode):
            return "not-regular"
        if opened.st_uid != os.getuid():
            return "not-owned"
        raw = handle.read(_AGENT_TOKEN_MAX_CHARS + 2)
    if len(raw) > _AGENT_TOKEN_MAX_CHARS + 1:
        return "oversized"
    try:
        token = raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return "foreign"
    if not token:
        return "empty"
    if len(token) > _AGENT_TOKEN_MAX_CHARS:
        return "oversized"
    if token == expected:
        return "complete"
    if expected.startswith(token):
        return "partial"
    return "foreign"


def _promote_spawn_credential(path: str, token: str, current_state: str) -> bool:
    """Install ``token`` at ``path`` (mode 0600) in one atomic step.

    The token is written and synced to an exclusive temporary file first, so
    ``path`` never shows a partial copy.  A missing path is claimed with
    link(2), which fails instead of replacing a credential that appeared in
    the meantime; an empty or partial regular file is replaced with rename(2),
    which swaps the directory entry and never writes through a symlink.
    """
    if current_state not in _SPAWN_CREDENTIAL_REPLACEABLE:
        return False
    temp = os.path.join(
        os.path.dirname(path),
        f".{os.path.basename(path)}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(temp, flags, 0o600)
    except OSError as e:
        logging.warning("failed to stage recovery credential %s: %s", path, e)
        return False
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(token)
            handle.flush()
            os.fsync(handle.fileno())
        # Re-inspect right before installing, so a credential that became
        # complete, foreign or a link since the first look is left alone.
        if _spawn_credential_state(path, token) != current_state:
            return False
        if current_state == "missing":
            os.link(temp, path)
        else:
            os.replace(temp, path)
        return True
    except OSError as e:
        logging.warning("failed to install recovery credential %s: %s", path, e)
        return False
    finally:
        try:
            os.unlink(temp)
        except OSError:
            pass


def _spawn_unavailable_error() -> dict | None:
    if sys.platform == "win32":
        from scripts.windows.spawn_catalog import UNAVAILABLE
        return {"ok": False, "error": UNAVAILABLE}
    return None


def _spawn_workspace_allowed(provider, directory):
    if (not isinstance(provider, str) or not provider or len(provider) > 64
            or not isinstance(directory, str) or not directory or len(directory) > 4096):
        return False
    try:
        connections = _standard_catalog_module().CONNECTIONS
        manifest = connections['read_manifest'](os.environ['AGENTSTACK_MANAGED_SPAWN_CONFIG'])
        _, spec = connections['resolve_connection'](manifest, provider)
        if manifest.get('enabled') is not True or 'allowed_workspaces' not in spec:
            return False
        folder = Path(directory).expanduser()
        if not folder.is_absolute():
            return False
        connections['require_workspace'](manifest, provider, folder)
        return True
    except (OSError, ValueError, KeyError, TypeError, RuntimeError):
        return False


def _spawn_fields(payload: dict) -> set[str]:
    allowed = {
        "parent", "parent_registration_id", "standalone", "task", "role", "group", "worktree",
        "worktree_base", "name", "dir", "provider", "model", "effort",
        "claude_chrome", "claude_chrome_device", "async", "dry_run", "headless", "emoji",
        "base", "tools", "harness", "helper_model", "url_index", "url_key", "web_search",
        "require_spawn_root", "dsh_approval_mode", "hermes_permission",
    }
    if str(payload.get("provider") or "").strip().lower() == "gemini":
        allowed.add("resources")
    return allowed


def _spawn_correction(payload: dict, result: dict) -> dict:
    """Local HTTP guidance only. Do not probe providers or copy request values."""
    error = result.get("error") or ""
    code = result["failure"]["code"]
    if code == "launch_folder":
        if result.get("error_code") == "connection_workspace_not_allowed":
            return {"hint": "Choose a workspace configured for this connection on the launch host."}
        return {"hint": "Use an existing absolute dir on the launch host. For scoped launches check GET /api/fs/dirs?mode=scope&path=… and use the returned path if allowed."}
    if code == "ego_profile_setup":
        return {"hint": "Check GET /api/spawn-names. Set tools.browser_auth to public (No sign-in) or login (Sign in). For login set tools.browser_profile to an authorized browser.login_profiles id."}
    if code in ("server_url_changed", "url_selection_required"):
        return {"hint": "Refresh the model from GET /api/spawn-names and copy url_index and url_key from the same row."}
    if code == "model_unavailable":
        if error == "unsupported harness":
            provider = str(payload.get("provider") or "claude").strip().lower()
            if provider in ("claude", "codex"):
                return {"hint": "Use harness " + ("claude-code" if provider == "claude" else "codex-cli") + " for this provider."}
            return {"hint": "Use an available dsh or hermes harness for a native connection. Check provider IDs in GET /api/spawn-names."}
        if error == "configured URL/model selection is unavailable":
            return {"hint": "Refresh the model from GET /api/spawn-names. Only for dynamic Local, copy url_index and url_key from that same row."}
        return {"hint": "Check GET /api/spawn-names for the exact provider and model IDs, an available harness and its supported efforts."}
    if code == "request_rejected":
        if error.startswith("unknown spawn fields:"):
            from difflib import get_close_matches
            allowed = _spawn_fields(payload)
            # Suggest only descriptive fields, never a change to permissions or parentage.
            choices = sorted((allowed - payload.keys()) & {
                "name", "role", "group", "task", "dir", "headless", "emoji",
                "provider", "model", "helper_model", "harness", "effort", "resources",
            })
            matches = set()
            for key in sorted(payload.keys() - allowed)[:8]:
                if len(key) <= 32:
                    matches.update(get_close_matches(key, choices, n=1, cutoff=0.8))
            if matches:
                return {"hint": "Did you mean " + ", ".join(sorted(matches)) + "?"}
        if error in ("parent name invalid", "task description required"):
            return {"hint": "Supply a nonempty task and your verified parent name (name@peer for a remote parent)."}
    return {}


def _spawn_request(payload: dict) -> tuple[dict | None, dict | None]:
    """Validate the provider-independent NEW AGENT fields of a payload."""
    allowed = _spawn_fields(payload)
    unknown = sorted(set(payload) - allowed)
    if unknown:
        return None, {"ok": False, "error": f"unknown spawn fields: {', '.join(unknown)}"}
    if "dry_run" in payload and not isinstance(payload["dry_run"], bool):
        return None, {"ok": False, "error": "dry_run must be boolean"}
    if "standalone" in payload and not isinstance(payload["standalone"], bool):
        return None, {"ok": False, "error": "standalone must be boolean"}
    if "headless" in payload and not isinstance(payload["headless"], bool):
        return None, {"ok": False, "error": "headless must be boolean"}
    if "emoji" in payload and not isinstance(payload["emoji"], str):
        return None, {"ok": False, "error": "emoji must be a string"}
    for field in ("task", "role", "group", "worktree_base", "name"):
        if payload.get(field) is not None and not isinstance(payload[field], str):
            return None, {"ok": False, "error": f"{field} must be a string"}
    standalone = payload.get("standalone", False)
    parent = payload.get("parent") or ""
    if not standalone and not isinstance(parent, str):
        return None, {"ok": False, "error": "parent name invalid"}
    require_spawn_root = payload.get("require_spawn_root", False)
    if type(require_spawn_root) is not bool:
        return None, {"ok": False, "error": "require_spawn_root must be boolean"}
    work_dir = payload.get("dir")
    if require_spawn_root and (not isinstance(work_dir, str) or not os.path.isabs(work_dir)):
        return None, {"ok": False, "error": _spawn_root_error(), "error_code": "launch_directory"}
    if work_dir is None or work_dir == "":
        work_dir = SOURCE_REPO
    if not _valid_spawn_path_text(work_dir):
        return None, {"ok": False, "error": "dir must be a path without control characters"}
    request = {
        "dry_run": payload.get("dry_run", False),
        "standalone": standalone,
        "parent": "" if standalone else parent.strip(),
        "task": (payload.get("task") or "").strip(),
        "role": (payload.get("role") or "").strip()[:40],
        "group": (payload.get("group") or "").strip()[:24],
        "worktree": bool(payload.get("worktree")),
        "worktree_base": (payload.get("worktree_base") or "").strip(),
        "requested_name": (payload.get("name") or "").strip(),
        "work_dir": os.path.expanduser(work_dir),
    }
    if (not standalone and _NAME_RE.fullmatch(request["parent"]) is None
            and agent_card.peer_parent_address(request["parent"]) is None):
        return None, {"ok": False, "error": "parent name invalid"}
    if not request["task"]:
        return None, {"ok": False, "error": "task description required"}
    return request, None


_CLAUDE_CHROME_DEVICE_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")


def _child_tools_module():
    """Load hooks/child_tools.py, the one parser of base/tools selections."""
    for path in (
        os.path.join(HOOKS_DIR, "child_tools.py"),
        os.path.join(os.path.dirname(HERE), "hooks", "child_tools.py"),
    ):
        if os.path.isfile(path):
            return _load_child_tools(path)
    raise RuntimeError("child_tools.py is unavailable")


@functools.lru_cache(maxsize=4)
def _load_child_tools(path):
    spec = importlib.util.spec_from_file_location("agentstack_child_tools", path)
    if spec is None or spec.loader is None:
        raise RuntimeError("child_tools.py is unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    # The browser picker and Windows MCP both need the interactive socket.
    # Share its probe and invalidation only within the same installation.
    if _is_wsl():
        anchor = Path(path).resolve().parents[1] / "dashboard" / "wsl_anchor.py"
        if anchor.is_file() and anchor == Path(HERE).resolve() / "wsl_anchor.py":
            module._EGO_ANCHOR = chrome_readiness._windows_anchor()
    return module


def _resolve_ego_profile(tools, tools_module, *, check_live=True):
    """Resolve a normalized ego choice against Settings and the installed profiles."""
    prefs = _browser_prefs()
    public = (prefs["public_profile"] or {}).get("id")
    logins = [entry["id"] for entry in prefs["login_profiles"]]
    profile, auth = tools.get("browser_profile"), tools.get("browser_auth")
    if not profile:
        if auth == "login":
            if len(logins) > 1:
                raise ValueError("ego_profile_required: choose one login profile with tools.browser_profile")
            if not logins:
                raise ValueError("ego_profile_required: configure one login profile in Settings")
            profile = logins[0]
        elif auth == "public":
            if not public:
                raise ValueError("ego_public_profile_required: set the public profile in Settings")
            profile = public
        else:
            raise ValueError("ego_profile_required: choose No sign-in or Sign in")
    if auth == "public" and profile != public:
        raise ValueError("ego_profile_missing: that id is not the public profile")
    if auth == "login" and profile not in logins:
        raise ValueError("ego_profile_missing: that id is not a configured login profile")
    if profile == public:
        auth = auth or "public"
    elif profile in logins:
        auth = auth or "login"
    else:
        raise ValueError("ego_profile_missing: choose a profile configured in Settings")
    if check_live:
        live = {entry["id"] for entry in tools_module.browser_profiles(strict=True)}
        if profile not in live:
            raise ValueError("ego_profile_missing: that profile is no longer in ego lite")
    return {**tools, "browser_profile": profile, "browser_auth": auth}


def _spawn_tools_args(payload: dict, provider: str, chrome: bool,
                      chrome_device: str, *, provider_id: str | None = None,
                      install_home: str | None = None) -> tuple[tuple[str, ...], str | None]:
    """Launcher arguments for the payload's base/tools, or an error message.

    Omitted fields add nothing. Explicit default/empty selections suppress
    installer defaults by passing --base default."""
    if "base" not in payload and "tools" not in payload:
        return (), None
    tools_module = _child_tools_module()
    base = payload.get("base")
    if base is not None and not isinstance(base, str):
        return (), "base must be a string"
    tools_payload = payload.get("tools")
    go_provider = str(provider_id or provider).lower() in {"go", "opencode", "opencode-go"} or str(provider_id or provider).lower().startswith("opencode")
    if (go_provider and isinstance(tools_payload, dict)
            and tools_payload.get("browser_mode") == "ego"
            and "browser_profile" not in tools_payload
            and "browser_auth" not in tools_payload):
        tools_payload = {**tools_payload, "browser_auth": "public"}
    try:
        spec = tools_module.normalize(base, tools_payload)
        tools_module.check_provider(spec, provider)
        # macOS normalization already assigns the managed relay. Elsewhere
        # the launcher cannot honor an unnamed screen after registration.
        screen = spec["tools"].get("screen")
        if screen and screen["server"] is None:
            return (), ("unsupported_mcp_selection: set tools.screen.server to the intended "
                        "screen server. Use orrery-screen only when offered for Computer use.")
        if provider == "claude":
            tools_module.merge_chrome(spec, chrome, chrome_device)
        if browser := spec["tools"].get("personal_browser"):
            _check_managed_personal_browser(browser)
    except ValueError as exc:
        return (), str(exc)
    args: list[str] = []
    if spec["base"] != "default":
        args += ["--base", spec["base"]]
    tools = spec["tools"]
    if tools.get("browser_mode") == "ego":
        if tools_module.ego_on_wsl():
            standalone = payload.get("standalone") is True
            key = {"claude": "claude-code", "codex-cli": "codex", "gemini": "antigravity",
                   "agy": "antigravity"}.get(provider, provider)
            sandbox = _ego_launch_sandboxes(
                standalone=standalone, dsh_approval_mode=payload.get("dsh_approval_mode"),
                install_home=install_home).get(key)
            reason = tools_module.ego_harness_reason(provider, legacy_new_spawn=True,
                                                     sandbox=sandbox, standalone=standalone)
            if reason:
                return (), reason
        try:
            tools = _resolve_ego_profile(tools, tools_module)
        except ValueError as exc:
            return (), str(exc)
    if "browser" in tools:
        device = tools["browser"]["device"]
        args += ["--tools", "browser:" + device if device else "browser"]
    if tools.get("browser_off"):
        args += ["--tools", "no-browser"]
    if "browser_mode" in tools:
        args += ["--tools", "browser-mode:" + tools["browser_mode"]]
    if tools.get("claude_extras"):
        args += ["--tools", "claude-extras"]
    if "efficient_file_io" in tools:
        mode = "on" if tools["efficient_file_io"] else "off"
        args += ["--tools", "efficient-file-io:" + mode]
    if "personal_browser" in tools:
        args += ["--tools", "browser-personal:" + tools["personal_browser"]]
    if "browser_profile" in tools:
        args += ["--tools", "browser-profile:" + tools["browser_profile"]]
    if "browser_auth" in tools:
        args += ["--tools", "browser-auth:" + tools["browser_auth"]]
    if "chrome_extension" in tools:
        args += ["--tools", "chrome-extension"]
    if tools.get("screen_off"):
        args += ["--tools", "no-screen"]
    if screen:
        args += ["--tools", f"screen:{screen['access']}:{screen['server']}"]
    approve_all = set(tools.get("approve_all", ()))
    for name in tools.get("mcp", ()):
        args += ["--tools", "mcp:" + name + (":all" if name in approve_all else "")]
    if not args and provider in ("claude", "codex", "dsh", "hermes"):
        # An explicit empty form selection must suppress installer defaults.
        args = ["--base", "default"]
    return tuple(args), None


def dynamic_effort_error(provider: str, model: str, effort: str, helper_model, url_key=None) -> dict | None:
    """Admission for a dynamic model's effort, before any server is contacted."""
    if helper_model not in (None, "same"):
        return {"ok": False, "error": "dynamic model effort is unreported; helper must be same"}
    levels, _default = _standard_catalog_module().declared_efforts_for(
        os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"), provider, model,
        url_key if isinstance(url_key, str) else None)
    if effort and effort not in (levels or ()):
        return {"ok": False, "error": "effort not supported for model",
                "error_code": "effort_not_declared"}
    return None


def do_spawn(payload: dict, *, model_only: bool = False) -> dict:
    """spawn フォーム payload から子エージェントを spawn して child name を返す。

    ``model_only`` answers whether the model can be chosen. An existing agent
    keeps its folder, so the rules for a new agent's folder do not apply.

    payload: {parent?, standalone?, name?, dir?, role?, group?, task,
              provider?, model?, effort?, claude_chrome?, claude_chrome_device?,
              base?, tools?, dsh_approval_mode?}.
    """
    if not isinstance(payload, dict):
        return {"ok": False, "error": "spawn payload must be an object"}
    harness = payload.get("harness")
    dsh_approval_mode = None
    hermes_permission = None
    if "dsh_approval_mode" in payload:
        if harness != "dsh":
            return {"ok": False, "error": "dsh_approval_mode requires the dsh harness",
                    "error_code": "invalid_dsh_approval_mode"}
        try:
            dsh_approval_mode = _standard_catalog_module().CONNECTIONS['validate_dsh_approval_mode'](
                payload["dsh_approval_mode"])
        except ValueError:
            return {"ok": False, "error": "Choose workspace-write, auto-review, or danger-full-access",
                    "error_code": "invalid_dsh_approval_mode"}
    if "hermes_permission" in payload:
        if harness != "hermes":
            return {"ok": False, "error": "hermes_permission requires the hermes harness",
                    "error_code": "invalid_hermes_permission"}
        if payload["hermes_permission"] not in ("workspace-write", "danger-full-access"):
            return {"ok": False, "error": "Choose workspace-write or danger-full-access",
                    "error_code": "invalid_hermes_permission"}
        hermes_permission = payload["hermes_permission"]
    if "attempt_id" in payload:
        return {"ok": False, "error": "attempt requests are no longer supported; use standard spawn",
                "error_code": "unsupported_attempt"}
    raw_provider = payload.get("provider") or "claude"
    if not isinstance(raw_provider, str):
        return {"ok": False, "error": "provider must be a string"}
    provider = raw_provider.strip().lower()
    native = {"claude": ("claude-code", "claudecode"),
              "codex": ("codex-cli", "codex"), "gemini": ("gemini",)}
    connection = {}
    connection_harnesses = ("dsh", "hermes")
    connection_defaults = ("deepseek", "strata")
    is_native = provider in connection_defaults
    catalog = ()
    if provider not in native:
        try:
            # New connection IDs are exact selectors, never aliases for a host.
            connections = _standard_catalog_module().CONNECTIONS
            connections['validate_id'](provider)
            if not is_native and raw_provider != provider:
                raise ValueError('invalid_connection_id')
            catalog = _spawn_catalog_providers()
            matches = [row for row in catalog if row.get('id') == provider]
            if len(matches) == 1:
                connection = matches[0]
                kind_args = {'kind': connection['kind']} if 'kind' in connection else {}
                connections['connection_kind'](provider, **kind_args)
                is_native = True
            elif len(matches) > 1:
                raise ValueError('ambiguous_connection_configuration')
        except ValueError as exc:
            if provider in connection_harnesses and str(exc) == "invalid_connection_id":
                choices = ", ".join((*native, *connection_defaults))
                return {"ok": False, "error": (
                    f"{exc}: {provider} is a harness. Use one of: {choices}, "
                    "or a connection ID from /api/spawn-names.")}
            return {'ok': False, 'error': str(exc)}
    if ((is_native and harness not in connection_harnesses)
            or (not is_native and "harness" in payload
                and harness not in native.get(provider, ()))):
        return {"ok": False, "error": "unsupported harness", "error_code": "unsupported_harness"}
    helper_model = payload.get("helper_model")
    web_search = payload.get('web_search')
    if web_search is not None and (not is_native or web_search not in ('exa', 'searxng')):
        return {'ok': False, 'error': 'web_search には native harness と exa または searxng が必要です'}
    if not is_native and ('url_index' in payload or 'url_key' in payload):
        return {'ok': False, 'error': 'url_index requires a dynamic Local connection'}
    if not is_native and helper_model not in (None, "same"):
        return {"ok": False, "error": "unsupported helper model"}
    for field in ("model", "effort"):
        if payload.get(field) is not None and not isinstance(payload[field], str):
            return {"ok": False, "error": f"{field} must be a string"}
    # Metadata is resolved here; launcher arguments only come from our spec.
    payload = {k: v for k, v in payload.items() if k not in ("harness", "helper_model")}
    if ("base" not in payload and "tools" not in payload
            and connection.get('relayed')):
        payload["base"] = "mail-only"
    unavailable = _spawn_unavailable_error()
    if unavailable:
        return unavailable
    _request, error = _spawn_request(payload)
    if error:
        return error
    if is_native and connection.get('workspace_restricted'):
        directory = _request.get('work_dir') or _request['dir']
        if not _spawn_workspace_allowed(provider, directory):
            return {'ok': False, 'error_code': 'connection_workspace_not_allowed',
                    'error': 'This connection is available only in its configured workspaces. Choose an allowed folder.'}
    claude_catalog = _claude_catalog() if provider == "claude" else None
    if claude_catalog and claude_catalog.error:
        return {"ok": False, "error": claude_catalog.error}
    if provider == "claude" and not payload.get("model") and payload.get("dry_run") is not True:
        # The omitted model becomes a formal ID here, and the launcher passes a
        # formal ID through unchecked: decide it against the claude the child
        # will run, found the way the launcher finds it. Without that answer,
        # stop before registering rather than decide on an old one.
        if _bind_claude_child_cli_path(HOOKS_DIR) is None:
            return {"ok": False, "error": "could not find the claude a child would run "
                    "(hooks/claude-child-bin.sh failed); choose a model explicitly or retry"}
    default_model = ''
    if provider == 'claude':
        default_model = _claude_spawn_default_model()
    elif connection.get('model_source') == 'opencode-go':
        default_model = connection['default_model']
    # Codex resolves its default from the current local catalog.
    model = (payload.get("model") or default_model).strip()
    effort = (payload.get("effort") or "").strip().lower()
    # Claude in Chrome. The request is authoritative: omitted / false means
    # inherit (no flag; the user's Claude settings decide), true adds --chrome,
    # and a deviceId implies true. The launcher's env defaults are stripped in
    # _spawn_launch so an unchecked box cannot be overridden by them.
    chrome = payload.get("claude_chrome", False)
    chrome_device = payload.get("claude_chrome_device", "")
    if not isinstance(chrome, bool):
        return {"ok": False, "error": "claude_chrome must be a boolean"}
    if not isinstance(chrome_device, str):
        return {"ok": False, "error": "claude_chrome_device must be a string"}
    chrome_device = chrome_device.strip()
    if chrome_device:
        if "claude_chrome" in payload and not chrome:
            return {"ok": False,
                    "error": "claude_chrome_device requires claude_chrome"}
        if not _CLAUDE_CHROME_DEVICE_RE.fullmatch(chrome_device):
            return {"ok": False,
                    "error": "claude_chrome_device must match [A-Za-z0-9._:-]{1,128}"}
        chrome = True
    if chrome and provider != "claude":
        return {"ok": False,
                "error": f"claude_chrome not supported for provider: {provider}"}
    # base / tools (hooks/child_tools.py). Everything that depends on the
    # child's final directory is checked again by the launcher, which fails
    # closed before tmux starts.
    tools_args, tools_error = _spawn_tools_args(payload, harness if is_native else provider, chrome, chrome_device, provider_id=provider)
    if tools_error:
        return {"ok": False, "error": tools_error}
    if provider == "claude":
        # Discovery only adds choices; only an explicit override restricts IDs.
        if (not _is_claude_model_id(model)
                or (claude_catalog.source == "override" and model not in claude_catalog.models)):
            return {"ok": False, "error": f"model not allowed for provider claude: {model}"}
        try:
            effort = claude_models_mod.resolve_effort(model, effort)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        chrome_args: tuple[str, ...] = ()
        if chrome_device:
            chrome_args = ("--claude-chrome-device", chrome_device)
        elif chrome:
            chrome_args = ("--claude-chrome",)
        spec = SpawnLaunchSpec(
            provider="claude", program="claude-code", model=model,
            script=SPAWN_SCRIPT, provider_args=chrome_args + tools_args,
            effort=effort, effort_arg=bool(effort),
        )
    elif provider == "codex":
        try:
            launcher = codex_models.resolve_launcher()
            catalog = codex_models.resolve_catalog(launcher=launcher)
            model_note = catalog.note if not model else ""
            model = codex_models.normalize_model(model, catalog=catalog)
            effort = codex_models.resolve_effort(model, effort, catalog)
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        spec = SpawnLaunchSpec(
            provider="codex", program="codex-cli", model=model,
            script=SPAWN_SCRIPT, effort=effort, model_note=model_note,
            provider_args=("--codex",) + tools_args,
            launcher_env=(("AGENTSTACK_CODEX_BIN", launcher.binary),) if launcher.binary else (),
            effort_arg=bool(effort),
        )
    elif is_native:
        helper_args = ()
        dynamic = connection.get('dynamic_models') is True
        dynamic_go = dynamic and connection.get('model_source') == 'opencode-go'
        if dynamic:
            error = dynamic_effort_error(provider, model, effort, helper_model, payload.get('url_key'))
            if error:
                return error
            try:
                if not dynamic_go and (not isinstance(payload.get('url_key'), str)
                        or not re.fullmatch(r'[0-9a-f]{64}', payload['url_key'])):
                    raise ValueError('url_selection_required')
                _standard_catalog_module().dynamic_selection(os.environ.get('AGENTSTACK_MANAGED_SPAWN_CONFIG'),
                    mode='legacy', backend=provider, harness=harness,
                    model=model, url_index=payload.get('url_index'), url_key=payload.get('url_key'),
                    effort=effort or None, dsh_approval_mode=dsh_approval_mode)
            except (ValueError, OSError, TypeError, KeyError) as exc:
                reason = str(exc)
                if reason in ('invalid_effort', 'effort_not_declared'):
                    return {'ok': False, 'error': 'effort not supported for model and harness',
                            'error_code': reason}
                if reason in ('server_url_changed', 'url_selection_required'):
                    return {'ok': False, 'error': 'configured URL/model selection is unavailable',
                            'error_code': 'spawn_pair_unavailable', 'launch_failure': {'code': reason}}
                hint = _spawn_harness_setup_hint(harness, reason)
                return {'ok': False, 'error': hint or 'configured URL/model selection is unavailable',
                        'error_code': 'spawn_pair_unavailable'}
        else:
            if 'url_index' in payload or 'url_key' in payload:
                return {'ok': False, 'error': 'url_index requires a dynamic Local connection'}
            selections = []
            for candidate in connection.get('models', []):
                if isinstance(candidate, dict) and candidate.get("id") == model:
                    selections.extend(h for h in candidate.get("harnesses", [])
                                      if h.get("id") == harness)
            selected = selections[0] if len(selections) == 1 else None
            if not selected or selected.get("available") is not True:
                hint = _spawn_harness_setup_hint(harness, selected.get("reason") if selected else None)
                return {"ok": False, "error": hint or "model and harness are unavailable",
                        "error_code": "spawn_pair_unavailable"}
            if effort and effort not in (selected.get("efforts") or []):
                return {"ok": False, "error": "effort not supported for model and harness"}
            if dsh_approval_mode is not None:
                try:
                    _standard_catalog_module().thin_launcher().selection(
                        os.environ.get('AGENTSTACK_MANAGED_SPAWN_CONFIG'), harness, provider, model,
                        effort=effort or None, dsh_approval_mode=dsh_approval_mode)
                except (ValueError, OSError, TypeError, KeyError) as exc:
                    hint = _spawn_harness_setup_hint(harness, str(exc))
                    return {'ok': False, 'error': hint or 'model and harness are unavailable',
                            'error_code': 'spawn_pair_unavailable'}
            try:
                helper = harness_helpers.validate_helper_model(helper_model,
                    selected.get('helper_models') or [harness_helpers.SAME])
            except ValueError:
                return {'ok': False, 'error': 'invalid helper model for model and harness',
                        'error_code': 'invalid_helper_model'}
            if helper != 'same':
                helper_args = ('--helper-model', helper)
        spec = SpawnLaunchSpec(
            provider=provider, program=harness, model=model, script=SPAWN_SCRIPT,
            provider_args=("--harness", harness, "--backend", provider)
                + (("--url-index", str(payload['url_index']), "--url-key", payload['url_key'])
                   if dynamic and not dynamic_go else ()) + helper_args
                + (('--web-search', web_search) if web_search else ())
                + (('--dsh-approval-mode', dsh_approval_mode) if dsh_approval_mode else ()) + tools_args,
            effort=effort, effort_arg=bool(effort),
            launcher_env=((("AGENTSTACK_HERMES_PERMISSION", hermes_permission),)
                          if hermes_permission else ()),
        )
    else:
        choices = dict.fromkeys((*native, *connection_defaults))
        choices.update((row["id"], None) for row in catalog if row.get("id"))
        choices.pop(provider, None)  # Gemini may have no runtime installed.
        hint = f"Use one of: {', '.join(choices)}."
        if provider == "antigravity":
            hint += ' Antigravity is the Gemini harness. Use "provider": "gemini".'
        return {"ok": False, "error": f"provider not allowed: {provider}. {hint}"}
    if model_only:
        return {"ok": True, "model": spec.model, "effort": spec.effort}
    return spawn_with_launch_spec(payload, spec)


def spawn_with_launch_spec(payload: dict, spec: SpawnLaunchSpec) -> dict:
    """Launch one child from a payload and a trusted, already-validated spec.

    This is the internal extension point for provider code running inside the
    dashboard process; the HTTP API only reaches ``do_spawn``.  From this call
    onward the spec's handoff files belong to the launch and are removed once
    no launcher can still read them.
    """
    if not isinstance(spec, SpawnLaunchSpec):
        raise TypeError("spawn_with_launch_spec requires a SpawnLaunchSpec")
    handoff = {"transferred": False}

    def discard_handoff() -> None:
        if payload.get("dry_run") is True or handoff.get('cleanup_unknown'):
            return
        for path in (*spec.handoff_paths, *handoff.get("launch_paths", ())):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                logging.warning("failed to remove spawn handoff %s: %s", path, e)

    try:
        unavailable = _spawn_unavailable_error()
        if unavailable:
            return unavailable
        request, error = _spawn_request(payload)
        if error:
            return error
        if (spec.provider not in ("claude", "codex") and spec.program not in harness_runtime.HARNESSES
                and (spec.program != "antigravity" or not spec.standalone_supported)
                and (payload.get("tools") or payload.get("base") not in (None, "default"))):
            return {"ok": False,
                    "error": f"base and tools are not supported for provider: {spec.provider}"}
        return _spawn_launch(payload, request, spec, handoff, discard_handoff)
    finally:
        if not handoff["transferred"]:
            discard_handoff()


def _spawn_env_overrides(payload: dict, spec: SpawnLaunchSpec) -> dict[str, str]:
    env = dict(spec.launcher_env)
    if spec.program == "antigravity":
        env["AGENTSTACK_PORT"] = str(PORT)
    if "headless" in payload:
        env["AGENTSTACK_AUTO_OPEN_CHILD"] = "0" if payload["headless"] else "1"
    return env


def _spawn_argv(request: dict, spec: SpawnLaunchSpec,
                child_name: str, token_file: str, task_file: str | None = None) -> list[str]:
    """Build both preview and actual launch arguments without side effects."""
    args = [spec.script, "--pre-registered", child_name, "--child-token-file", token_file]
    if request["standalone"]:
        args.append("--standalone")
    if task_file is not None:
        args.extend(["--embed-task", "--task-file", task_file])
    args.extend(spec.provider_args)
    args.extend(["--model", spec.model])
    if spec.effort_arg:
        args.extend(["--effort", spec.effort])
    if request["worktree"] or spec.worktree_required:
        args.append("--worktree")
        if request["worktree_base"]:
            args.extend(["--worktree-base", request["worktree_base"]])
    # Keep the directory in the second positional slot even if it disappears
    # before exec. The launcher will then reject it instead of using its cwd.
    task_arg = "" if task_file is not None else request["task"][:4000 if request["standalone"] else 80]
    args.extend([task_arg, request["work_dir"]])
    return args


def _codex_self_update_on_screen(session: str) -> bool | None:
    """Whether Codex is replacing itself, or None if the pane is unreadable.

    A global npm install renames directories as it goes; killing it midway
    left neither the old nor the new codex usable on the machine (#60).
    """
    try:
        result = _tmux_run(['capture-pane', '-t', f'={session}', '-p'], capture_output=True, text=True, timeout=5)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    if result.returncode != 0 or not isinstance(result.stdout, str):
        return None
    return "Updating Codex via" in result.stdout


def _failed_spawn_cleanup(script: str, child_name: str, environment: dict) -> bool:
    """The common launcher-owned cleanup decides what material to retain."""
    helper = Path(script).with_name('cleanup-child-agent.sh')
    if not helper.is_file():
        return False
    try:
        result = subprocess.run(['/bin/bash', str(helper), child_name],
            env=environment, capture_output=True, text=True, timeout=_SPAWN_FAILURE_CLEANUP_SECONDS)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _spawn_launch(payload: dict, request: dict, spec: SpawnLaunchSpec,
                  handoff: dict, discard_handoff) -> dict:
    standalone = request["standalone"]
    parent = request["parent"]
    task = request["task"]
    role = request["role"]
    group = request["group"]
    worktree = request["worktree"] or spec.worktree_required
    worktree_base = request["worktree_base"]
    requested_name = request["requested_name"]
    work_dir = request["work_dir"]
    require_spawn_root = payload.get("require_spawn_root") is True
    provider = spec.provider
    program = spec.program
    model_str = spec.model
    effort = spec.effort
    launch_notices = {"model_note": spec.model_note} if spec.model_note else {}
    if spec.worktree_required and not request["worktree"]:
        launch_notices["worktree_notice"] = (
            "Delegated Antigravity agents use a worktree to store their managed .agents settings."
        )

    if standalone and not spec.standalone_supported:
        return {"ok": False,
                "error": f"standalone not supported for provider {provider}"}
    wsl = _is_wsl()
    if _INSTANCE_SCOPE is not None and wsl and not require_spawn_root:
        resolved = _resolve_spawn_directory(work_dir)
        if resolved is None:
            return {"ok": False, "error": _spawn_root_error()}
        work_dir = resolved[0]
        request = {**request, "work_dir": work_dir}
    if wsl and {"screen:read:orrery-screen", "screen:operate:orrery-screen"}.intersection(spec.provider_args):
        reason = _spawn_computer_catalog().get("computer_use_reason")
        if reason:
            return {"ok": False, "error": reason}
    if requested_name and agent_card.SPAWN_NAME.fullmatch(requested_name) is None:
        return {"ok": False, "error": "name invalid"}
    if requested_name and _spawn_name_status(requested_name) != "available":
        return {"ok": False, "error": "name is occupied or cannot be verified"}
    if not require_spawn_root and not os.path.isdir(work_dir):
        return {"ok": False, "error": f"dir does not exist: {work_dir}"}
    if not os.path.exists(spec.script):
        return {"ok": False, "error": f"spawn script missing: {spec.script}"}
    project_key = _project_key()
    if not project_key:
        return {"ok": False, "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}

    if require_spawn_root and not _spawn_root_matches(work_dir):
        return {"ok": False, "error": _spawn_root_error(), "error_code": "launch_directory"}
    peer_parent = agent_card.peer_parent_address(parent)
    if peer_parent:
        resolved, error = _resolve_peer_spawn_parent(*peer_parent)
        if error:
            return {"ok": False, "error": error}
        parent, parent_id = resolved
        expected_id = payload.get("parent_registration_id", parent_id)
        if type(expected_id) is not int or expected_id != parent_id:
            return {"ok": False, "error": "remote parent registration changed"}
    elif "parent_registration_id" in payload:
        return {"ok": False, "error": "remote parent required"}
    # The peer cannot author Mail on this instance. Use the launcher's private
    # embedded task handoff unless the provider already hands off its own task.
    embed_task = bool(peer_parent and spec.task_mail)
    if request["dry_run"]:
        return {
            "ok": True, "dry_run": True, "provider": provider,
            **launch_notices,
            "model": model_str, "effort": effort, "dir": work_dir,
            "standalone": standalone, "worktree": worktree,
            "argv": _spawn_argv(request, spec, requested_name or "<child-name>",
                                "<child-token-file>", "<child-task-file>" if embed_task else None),
            "launcher_env": _spawn_env_overrides(payload, spec),
        }
    tool_fields = {}
    if parent:
        tool_fields = {"tools_defaulted": "tools" not in payload,
                       **agent_card.launch_tool_permissions(None)}

    if not standalone and not peer_parent:
        parent_token, error = _verify_local_spawn_parent(parent, project_key)
        if error:
            return {"ok": False, **launch_notices, "error": error}

    if not requested_name:
        requested_name = _suggest_any_spawn_name() or ""
        if not requested_name:
            return {"ok": False,
                    "error": "no available agent name could be verified"}

    task_short = task[:80]

    # 1) Always send an explicit hyphenated request name.  The response name
    # is authoritative and may be separator-less on a local patched server.
    child_token = secrets.token_urlsafe(32)
    parent_binding = f"{parent}#{parent_id}" if peer_parent else None
    reg = _mcp_call("register_agent", {
        "project_key": project_key,
        "program": program,
        "model": model_str,
        "task_description": task_short,
        "registration_token": child_token,
        "name": requested_name,
        **({"peer_parent": parent_binding} if parent_binding else {}),
    })
    if not reg["ok"]:
        return {"ok": False,
                "error": f"register_agent failed: {reg.get('error')}"}
    registration = reg["data"] or {}
    if parent_binding and registration.get("peer_parent") != parent_binding:
        return {"ok": False, "error": "Mail did not confirm the remote parent binding",
                "registration_retained": True}
    child_name = registration.get("name", "")
    if not child_name or _NAME_RE.fullmatch(child_name) is None:
        return {"ok": False,
                "error": f"invalid child name from register: {child_name!r}"}
    server_token = registration.get("registration_token", "")
    if not isinstance(server_token, str):
        server_token = ""
    effective_child_token = server_token.strip() or child_token
    registered_agent_id = registration.get("id")
    name_substituted = not _same_agent_name(child_name, requested_name)
    if name_substituted:
        logging.warning("spawn register normalized requested name %r to %r", requested_name, child_name)
        # A log line nobody reads is how this stayed invisible. Persist it so
        # the agent carries the discrepancy in the UI for as long as it exists.
        _record_name_substitution(child_name, requested_name)
    else:
        # Hyphen/space/case-only differences are the same identity. Report the
        # name that was actually granted so callers never show a phantom ask.
        requested_name = child_name

    # 2) role/group annotation (best-effort, failure is non-fatal)
    annot_status = "skipped"
    if role or group:
        try:
            ar = _write_annotation(child_name, role, group)
            annot_status = "ok" if ar.get("ok") else f"fail:{ar.get('error')}"
        except Exception as e:  # noqa: BLE001
            annot_status = f"err:{e}"

    def retained_registration_error(
            error: str, *, registration_may_remain: bool = False, **extra) -> dict:
        """Report a post-registration failure without pretending it rolled back.

        The dashboard's service credential can create registrations, but it is
        intentionally not used as an owner credential to delete them.  Keep
        this explicit so callers do not retry and silently create more junk
        identities.
        """
        registration_status = "may remain" if registration_may_remain else "remains"
        result = {
            "ok": False,
            **launch_notices,
            "error": (
                f"{error}; child registration '{child_name}' {registration_status} because "
                "the dashboard server has no permission to delete it"
            ),
            "child_name": child_name,
            "requested_name": requested_name,
            "name_substituted": name_substituted,
            "annot": annot_status,
            "registration_retained": True,
        }
        result.update(extra)
        return result

    requires_child_binding = provider in {"claude", "codex"} or (provider == "gemini" and spec.standalone_supported)
    if requires_child_binding and (
        type(registered_agent_id) is not int or registered_agent_id <= 0
    ):
        return retained_registration_error(
            "register_agent returned no positive numeric id for child binding")

    # Registration defaults are contact-gated on ORRERY Mail. Match the
    # normal launcher path and open the new child before delivering its task.
    # The live schema removes registration_token for lenient builds that do
    # not accept it, while strict builds receive the server-issued credential.
    contact = _mcp_call("set_contact_policy", {
        "project_key": project_key,
        "agent_name": child_name,
        "policy": "open",
        "registration_token": effective_child_token,
    })
    if not contact["ok"]:
        return retained_registration_error(
            f"set_contact_policy failed: {contact.get('error')}")

    # 3) Send task Mail for local delegations that use inbox delivery.
    if not standalone and not peer_parent and spec.task_mail:
        task_preview = " ".join(task.split())[:50]
        subject = f"タスク依頼: {task_preview}"
        body_lines = [
            "> [via dashboard +NEW AGENT]",
            "",
            "## 依頼内容", "", task, "",
            "## 補足", "",
            f"- 親エージェント: {parent}",
            "- spawn 元: dashboard `+ NEW AGENT` (POST /api/spawn)",
        ]
        if _INSTANCE_SCOPE is None:
            body_lines.append(f"- ORRERY Mail の project_key は `{project_key}` を使うこと "
                              "(cwd ではない、特に worktree モード時は必須)")
        if worktree:
            body_lines += [
                f"- 分離 worktree モードで起動 (branch: exp/{child_name})",
                f"- worktree base: {worktree_base or 'HEAD'}",
                f"- worktree dir: {os.path.join(_worktree_root(), child_name)}",
            ]
        body_lines += [
            "- 完了したら親に reply してください。",
        ]
        snd = _mcp_call("send_message", {
            "project_key": project_key,
            "sender_name": parent,
            "to": [child_name],
            # The parent's audit copy. wake="to" wakes the child only so the
            # parent's bcc copy does not trigger a notification for its own task mail.
            "bcc": [parent],
            "wake": "to",
            "subject": subject,
            "body_md": "\n".join(body_lines),
            "importance": "high",
            "sender_token": parent_token,
        })
        if not snd["ok"]:
            return retained_registration_error(
                f"send_message failed: {snd.get('error')}")

    # 4) spawn_child.sh --pre-registered を background で起動
    token_file = ""
    token_created = False
    log_fh = None
    log_path = None

    token_key = re.sub(r"[^A-Za-z0-9_.-]", "_", child_name)
    owner_credential = os.path.join(RUNTIME_DIR, f"agent_token_{token_key}")

    def remove_spawn_credentials(keep_owner_credential: bool = False) -> None:
        """Remove both the one-shot handoff and any launcher-persisted copies.

        ``keep_owner_credential`` removes only the one-shot handoff; callers
        use it once ``retain_recovery_credential`` has decided what survives.
        """
        nonlocal token_created
        paths = []
        if token_created and token_file:
            paths.extend([token_file, f"{token_file}.binding.json"])
        if not keep_owner_credential:
            paths.extend([
                owner_credential,
                os.path.join(RUNTIME_DIR, "child-agents", f"{child_name}.json"),
            ])
        for path in paths:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            except OSError as e:
                logging.warning(
                    "failed to remove failed-spawn credential %s: %s", path, e)
        token_created = False

    def retain_recovery_credential() -> tuple[str, dict]:
        """Keep one usable owner credential after a launcher's cleanup was killed.

        The launcher may have died before, during, or after copying the
        one-shot handoff to the owner path.  Prefer the owner path, the only
        one cleanup-child-agent.sh reads: keep it when complete, or install the
        unconsumed handoff there when it is missing, empty or a partial copy.
        Otherwise keep the handoff itself and say where it is, or say that no
        usable copy is left.  Returns the error clause and result fields.
        """
        nonlocal token_created
        owner_state = _spawn_credential_state(owner_credential, effective_child_token)
        handoff_state = (
            _spawn_credential_state(token_file, effective_child_token)
            if token_created and token_file else "missing")
        promoted = False
        if owner_state in _SPAWN_CREDENTIAL_REPLACEABLE and handoff_state == "complete":
            promoted = _promote_spawn_credential(
                owner_credential, effective_child_token, owner_state)
            owner_state = _spawn_credential_state(owner_credential, effective_child_token)
        if owner_state == "complete":
            remove_spawn_credentials(keep_owner_credential=True)
            origin = ("installed from the unconsumed one-shot handoff at"
                      if promoted else "kept at")
            return (
                f"owner credential {origin} {owner_credential}; "
                f"cleanup-child-agent.sh {child_name} can retire the "
                "registration with it and requests release of its file "
                "reservations, but does not remove the worktree or branch",
                {"recovery_credential": owner_credential,
                 "cleanup_child_agent_can_recover": True})
        owner_text = _SPAWN_CREDENTIAL_STATE_TEXT.get(owner_state, owner_state)
        if handoff_state == "complete":
            # The handoff is now the only usable copy: hand it to the human.
            token_created = False
            return (
                "the only usable owner credential is the unconsumed one-shot "
                f"handoff kept at {token_file}; {owner_credential} is "
                f"{owner_text} and was left untouched, and "
                "cleanup-child-agent.sh reads only that path, so it cannot "
                "retire this child or release its file reservations",
                {"recovery_credential": token_file,
                 "cleanup_child_agent_can_recover": False})
        handoff_text = _SPAWN_CREDENTIAL_STATE_TEXT.get(handoff_state, handoff_state)
        remove_spawn_credentials(keep_owner_credential=True)
        return (
            f"no usable owner credential remains ({owner_credential} is "
            f"{owner_text}; the one-shot handoff is {handoff_text}), so "
            "cleanup-child-agent.sh cannot retire this child or release its "
            "file reservations",
            {"recovery_credential": None,
             "cleanup_child_agent_can_recover": False})

    spawn_stop_confirmed = False
    launcher_started = None

    def kill_spawn_session() -> bool:
        nonlocal spawn_stop_confirmed
        spawn_stop_confirmed = False
        if log_path is None:
            # Logging failed before the launcher started: no session ownership.
            return False
        if provider == "codex" and launcher_started is not None:
            _remember_failed_codex_launch(child_name, registered_agent_id, launcher_started)
        tail, _ = _spawn_log_tail_and_reason(log_path)
        if any(marker in tail for marker in (
                "Harness start/stop unconfirmed; recovery state retained",
                "[spawn_child] creation unconfirmed; recovery state and worktree retained")):
            # The launcher never acknowledged ownership of this session.
            return False
        try:
            probe = _tmux_run(['has-session', '-t', f'={child_name}'], capture_output=True, text=True, timeout=5)
            if probe.returncode == 0:
                updating = _codex_self_update_on_screen(child_name) if provider == "codex" else False
                if updating is True:
                    print(f"spawn {child_name}: Codex is updating itself; session left running (#60)", file=sys.stderr)
                    return False
                if updating is False:
                    killed = _tmux_run(['kill-session', '-t', f'={child_name}'], capture_output=True, text=True, timeout=5)
                    spawn_stop_confirmed = killed.returncode == 0
            elif (getattr(probe, 'stderr', '') or '').startswith("can't find session:"):
                spawn_stop_confirmed = True
        except (OSError, RuntimeError, subprocess.SubprocessError):
            pass
        if not spawn_stop_confirmed:
            # A failed capture or guarded target refusal can mean the session
            # disappeared mid-cleanup. Confirm absence without targeting it.
            listed = _tmux_observed(['list-sessions', '-F', '#{session_name}'])
            spawn_stop_confirmed = listed is not None and child_name not in listed.splitlines()
        return spawn_stop_confirmed

    def failed_spawn_result(error, **fields):
        nonlocal token_created
        cleanup_env = {**env, 'AGENTSTACK_RUNTIME_DIR': RUNTIME_DIR,
                       'AGENTSTACK_HOOKS_DIR': str(Path(spec.script).parent),
                       'AGENTSTACK_PROJECT_KEY': project_key}
        owner_ready = False
        if spawn_stop_confirmed:
            owner_state = _spawn_credential_state(owner_credential, effective_child_token)
            if (owner_state in _SPAWN_CREDENTIAL_REPLACEABLE and token_created and token_file
                    and _spawn_credential_state(token_file, effective_child_token) == "complete"):
                _promote_spawn_credential(owner_credential, effective_child_token, owner_state)
                owner_state = _spawn_credential_state(owner_credential, effective_child_token)
            owner_ready = owner_state == "complete"
        try:
            cleaned = owner_ready and _failed_spawn_cleanup(spec.script, child_name, cleanup_env)
        except Exception:
            # Preserve the original launcher cause even if cleanup itself fails.
            cleaned = False
        if cleaned:
            # A successful cleanup may intentionally retain a resumable child.
            # Only the consumed one-shot handoff is ours to discard here.
            remove_spawn_credentials(keep_owner_credential=True)
            return retained_registration_error(error, **fields)
        token_created = False
        handoff['cleanup_unknown'] = True
        return retained_registration_error(
            error + '; cleanup is unconfirmed; owner state and credential handoff were retained',
            cleanup_incomplete=True, cleanup_state='unknown', **fields)

    token_dir = os.path.join(RUNTIME_DIR, "spawn-tokens")
    task_file = None
    launch_paths = handoff.setdefault("launch_paths", [])
    try:
        os.makedirs(token_dir, mode=0o700, exist_ok=True)
        os.chmod(token_dir, 0o700)
        if embed_task:
            with tempfile.NamedTemporaryFile(dir=token_dir, prefix=f"task-{child_name}-",
                                             mode="w", encoding="utf-8", delete=False) as fh:
                task_file = fh.name
                launch_paths.append(task_file)
                fh.write(task)
        token_file = os.path.join(
            token_dir, f"{child_name}.{secrets.token_hex(8)}.token")
        open_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            open_flags |= os.O_NOFOLLOW
        fd = os.open(token_file, open_flags, 0o600)
        token_created = True
        with os.fdopen(fd, "w") as f:
            f.write(effective_child_token)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(token_file, 0o600)
        if requires_child_binding or program in harness_runtime.HARNESSES:
            binding_file = f"{token_file}.binding.json"
            binding_fd = os.open(binding_file, open_flags, 0o600)
            with os.fdopen(binding_fd, "w") as f:
                json.dump(
                    {
                        "agent_id": registered_agent_id,
                        "agent_name": child_name,
                        "project_key": project_key,
                        "program": program,
                    },
                    f,
                    separators=(",", ":"),
                    sort_keys=True,
                )
                f.write("\n")
                f.flush()
                os.fsync(f.fileno())
            os.chmod(binding_file, 0o600)
    except Exception as e:  # noqa: BLE001
        remove_spawn_credentials()
        return retained_registration_error(f"spawn handoff write failed: {e}")

    env = os.environ.copy()
    # Provider values first: the identity/context keys below always win.
    env.update(_spawn_env_overrides(payload, spec))
    if env.get("AGENTSTACK_EGO_SHIM_DIR"):
        scrub = getattr(_resume_child_tools(), "ego_launch_environment", None)
        if scrub:
            env = scrub(env)
    env.pop("WSL_INTEROP", None)
    windows_tools = {"browser", "chrome-extension", "browser-mode:personal", "browser-mode:ego",
                     "--claude-chrome", "--claude-chrome-device"}
    if _is_wsl() and any(arg.startswith(("screen:", "browser:")) or arg in windows_tools for arg in spec.provider_args):
        if interop := _screen_http().wsl_launch_interop():
            env["WSL_INTEROP"] = interop
    # A dashboard request states Claude in Chrome explicitly (spec.provider_args);
    # the CLI env defaults would otherwise turn an unchecked box back on.
    env.pop("AGENTSTACK_CLAUDE_CHILD_CHROME", None)
    env.pop("AGENTSTACK_CLAUDE_CHILD_CHROME_DEVICE", None)
    # The standard launcher resolves defaults in the final working directory.
    # Explicit base or tools already take precedence via _spawn_tools_args.
    if spec.provider not in ("claude", "codex", "gemini") and spec.program not in harness_runtime.HARNESSES:
        env.pop("AGENTSTACK_CHILD_DEFAULT_TOOLS", None)
    if spec.provider == "codex" and not env.get("AGENTSTACK_PYTHON", "").strip():
        # Direct development servers need the same interpreter as the API;
        # installed services already carry the installer's pinned interpreter.
        env["AGENTSTACK_PYTHON"] = sys.executable
    if standalone:
        env.pop("PARENT_AGENT", None)
    else:
        env["PARENT_AGENT"] = parent
    env["PROJECT_KEY"] = project_key
    if _INSTANCE_SCOPE is not None:
        env["AGENTSTACK_PROJECT_KEY"] = project_key
    # launchd の最小 PATH には ~/.local/bin が無く、spawn_child.sh が tmux 内で
    # 起動する `zsh -lc` は非対話シェルのため ~/.zshrc を source せず claude が
    # PATH に乗らない (cold start で claude 即落ち → tmux session が cleanup-
    # child-agent.sh で kill され "can't find pane" になる)。ここで明示的に
    # ~/.local/bin を先頭に挿しておく (Claude CLI の標準インストール位置)。
    home_local = os.path.expanduser("~/.local/bin")
    current_path = env.get("PATH", "")
    if home_local not in current_path.split(":"):
        env["PATH"] = f"{home_local}:{current_path}" if current_path else home_local
    env.pop("AGENTSTACK_SPAWN_PHASE_FILE", None)
    phase_file = None
    phase = None
    pending = None
    try:
        if worktree:
            fd, phase_path = tempfile.mkstemp(prefix="checkout-", dir=token_dir)
            os.close(fd)
            phase_file = Path(phase_path)
            launch_paths.append(phase_path)
            env["AGENTSTACK_SPAWN_PHASE_FILE"] = phase_path
        log_dir = os.path.join(HERE, "logs")
        os.makedirs(log_dir, exist_ok=True)
        log_fh = tempfile.NamedTemporaryFile(
            dir=log_dir, prefix=f"spawn-{child_name}-", suffix=".log", mode="w+b", buffering=0, delete=False)
        log_path = log_fh.name
        ts = datetime.now(timezone.utc).isoformat()
        log_fh.write(
            f"\n=== {ts} spawn child={child_name} parent={parent} "
            f"provider={provider} model={model_str} effort={effort or '-'} "
            f"standalone={standalone} worktree={worktree} ===\n".encode())
        if spec.model_note:
            log_fh.write(f"note: {spec.model_note}\n".encode())
        if "worktree_notice" in launch_notices:
            log_fh.write(f"note: {launch_notices['worktree_notice']}\n".encode())
        if require_spawn_root and not _spawn_root_matches(work_dir):
            remove_spawn_credentials(keep_owner_credential=True)
            return retained_registration_error(_spawn_root_error(), error_code="launch_directory")
        args = _spawn_argv(request, spec, child_name, token_file, task_file)
        launcher_started = time.time()
        proc = subprocess.Popen(args, stdout=log_fh, stderr=log_fh, env=env,
                                start_new_session=True)

        # The launcher performs readiness/death detection and consumes the
        # one-shot token before returning.  Wait for that verdict instead of
        # treating a briefly-created tmux session as success.
        def signal_launcher(signum: int, *, process_group: bool) -> None:
            if process_group:
                # start_new_session made the launcher its group leader, so the
                # group also reaches whichever helper it is waiting on.
                os.killpg(proc.pid, signum)
            elif signum == signal.SIGTERM:
                proc.terminate()
            else:
                proc.kill()

        grace = _spawn_termination_grace(spec)

        def stop_launcher(*, process_group: bool) -> bool:
            """TERM the launcher; True when it exited within its grace."""
            try:
                signal_launcher(signal.SIGTERM, process_group=process_group)
                proc.wait(timeout=grace)
                return True
            except Exception:  # noqa: BLE001
                pass
            try:
                signal_launcher(signal.SIGKILL, process_group=process_group)
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=_SPAWN_KILL_REAP_SECONDS)
            except Exception:  # noqa: BLE001
                pass
            return False

        def set_phase(value):
            nonlocal phase
            phase = value
            if pending is not None:
                _spawn_launch_record(child_name, {**pending, "phase": value})

        def settle() -> dict:
            if hasattr(proc, "wait"):
                try:
                    returncode = (_wait_spawn_with_checkout(proc, phase_file, set_phase) if phase_file
                                  else proc.wait(timeout=_SPAWN_READINESS_TIMEOUT_SECONDS))
                except subprocess.TimeoutExpired:
                    process_group = spec.signal_process_group or phase == "checkout"
                    stopped = stop_launcher(process_group=process_group)
                    kill_spawn_session()
                    if phase == "checkout":
                        error = f"worktree checkout did not finish within {_SPAWN_WORKTREE_TIMEOUT_SECONDS:g}s"
                    else:
                        error = ("spawn launcher did not finish readiness checks "
                                 f"within {_SPAWN_READINESS_TIMEOUT_SECONDS:g}s")
                    if stopped or not process_group:
                        return failed_spawn_result(
                            error, registration_may_remain=process_group)
                    # The launcher's own cleanup was killed midway, so nothing
                    # it created is known to be gone.  Say so, and keep a
                    # credential that can still release and retire it.
                    recovery, fields = retain_recovery_credential()
                    return retained_registration_error(
                        f"{error}; its cleanup did not finish within {grace:g}s "
                        "of SIGTERM and was killed, so its file reservations, "
                        "registration, worktree and branch may remain; "
                        f"{recovery}",
                        cleanup_incomplete=True, **fields)
                if returncode != 0:
                    kill_spawn_session()
                    tail, reason = _spawn_log_tail_and_reason(log_path)
                    action = "worktree checkout" if phase == "checkout" else "spawn launcher"
                    error = f"{action} exited with status {returncode}"
                    return failed_spawn_result(
                        f"{reason} ({error})" if reason else error,
                        detail=tail, **_spawn_log_failure(log_path))

            probe = _tmux_run(['has-session', '-t', f'={child_name}'], capture_output=True, text=True)
            if probe.returncode:
                kill_spawn_session()
                tail, reason = _spawn_log_tail_and_reason(log_path)
                error = "spawn launcher exited before a live tmux session was created"
                return failed_spawn_result(
                    f"{reason} ({error})" if reason else error,
                    detail=tail, **_spawn_log_failure(log_path))
            if tool_fields:
                state = _card_child_state(Path(RUNTIME_DIR) / "child-agents", child_name,
                                          {"agent_id": registered_agent_id, "project_key": project_key,
                                           "program": program})
                if isinstance(plan := state.get("gemini_launch"), dict):
                    permissions = _card_antigravity_permissions(plan, None, project_key, "")
                    tool_fields.update({key: permissions.get(key) for key in
                                        ("computer_use", "browser_use", "browser_mode")})
                else:
                    tool_fields.update(agent_card.launch_tool_permissions(state.get("spawn_tools")))
            return {
                "ok": True,
                **launch_notices,
                **tool_fields,
                "child_name": child_name,
                "requested_name": requested_name,
                "name_substituted": name_substituted,
                "tmux_session": child_name,
                "annot": annot_status,
                "worktree": worktree,
                "standalone": standalone,
                "provider": provider,
                "model": model_str,
                "effort": effort or None,
            }

        if payload.get("async") is True:
            # The verdict is unchanged; only who waits for it. The page closes
            # its modal now and reads the outcome from /api/spawn-status, so a
            # ten-second readiness wait no longer holds a dialog open over the
            # rest of the UI. The thread owns the log handle from here.
            pending = {
                "ok": True,
                **launch_notices,
                **tool_fields,
                "pending": True,
                "child_name": child_name,
                "requested_name": requested_name,
                "name_substituted": name_substituted,
                "tmux_session": child_name,
                "annot": annot_status,
                "worktree": worktree,
                "standalone": standalone,
                "provider": provider,
                "model": model_str,
                "effort": effort or None,
                # How long the page waits for the verdict; from the spec and
                # server constants only, never from the payload.
                "verdict_deadline_seconds": _spawn_verdict_deadline_seconds(spec, worktree=worktree),
            }
            _spawn_launch_record(child_name, pending)
            owned_log = log_fh

            def runner() -> dict:
                try:
                    try:
                        verdict = settle()
                    except Exception as e:
                        kill_spawn_session()
                        verdict = failed_spawn_result(f"spawn launch failed: {e}")
                except Exception:
                    handoff["cleanup_unknown"] = True
                    verdict = retained_registration_error("spawn cleanup failed", cleanup_incomplete=True)
                finally:
                    try:
                        _archive_spawn_log(owned_log)
                    except Exception:
                        logging.warning("Spawn log archive failed for %s", child_name)
                    try:
                        discard_handoff()
                    except Exception:
                        logging.warning("Spawn handoff cleanup failed for %s", child_name)
                if not verdict["ok"]:
                    if type(registered_agent_id) is int:
                        verdict["child_agent_id"] = registered_agent_id
                    if parent:
                        verdict["parent_notice"] = "sending"
                recorded = _spawn_launch_record(child_name, verdict)
                if not verdict["ok"] and parent:
                    notice = _notify_spawn_failure(project_key, child_name, effective_child_token,
                                                   parent, recorded["failure"])
                    updated = {**recorded, "parent_notice": notice}
                    with _SPAWN_LAUNCHES_LOCK:
                        entry = _SPAWN_LAUNCHES.get(child_name)
                        if entry and entry["result"] is recorded:
                            entry["result"] = updated
                    return updated
                return recorded

            response = pending
            try:
                threading.Thread(target=runner, name=f"spawn-{child_name}", daemon=True).start()
            except RuntimeError:
                # No pending response has gone out. Keep ownership and perform
                # the same bounded readiness check in the request thread.
                logging.warning("Spawn worker unavailable for %s; waiting synchronously", child_name)
                response = runner()
            log_fh = None
            handoff["transferred"] = True
            return response

        result = settle()
    except Exception as e:  # noqa: BLE001
        kill_spawn_session()
        return failed_spawn_result(f"spawn launch failed: {e}")
    finally:
        if log_fh is not None:
            _archive_spawn_log(log_fh)

    return result


_AGENT_PROCESS_NAMES = {"claude", "codex", "node", "agy"}


def _tmux_session_env(session: str, key: str) -> str:
    """Read one tmux session environment value without executing shell text."""
    if not _valid(session) or re.fullmatch(r"[A-Z0-9_]+", key or "") is None:
        return ""
    result = _tmux_run(['show-environment', '-t', f'={session}', key], capture_output=True, text=True, timeout=3)
    if result.returncode != 0:
        return ""
    line = (result.stdout or "").strip()
    prefix = f"{key}="
    return line[len(prefix):] if line.startswith(prefix) else ""


def _fresh_agent_process_pid(session: str, program: str | None) -> int | None:
    """Re-read tmux + ps immediately before a destructive provider signal."""
    if not _valid(session) or not _supports_agent_process_liveness(program):
        return None
    pane = _tmux_run(['display-message', '-t', session, '-p', '#{pane_pid}'], capture_output=True, text=True, timeout=3)
    try:
        pane_pid = int((pane.stdout or "").strip()) if pane.returncode == 0 else 0
    except ValueError:
        return None
    if pane_pid <= 0:
        return None
    try:
        measured = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,comm="],
            capture_output=True, text=True, timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if measured.returncode != 0:
        return None
    return _agent_process_pid(pane_pid, _parse_process_tree(measured.stdout), program)


def _pane_agent_process(session: str, ps_output: str | None = None) -> str:
    """Name of a live agent process (claude / codex / node) under the pane, or "".

    `#{pane_current_command}` is the foreground process *group leader*, and
    under a `bash -lc '… codex …'` wrapper (Linux / WSL2: no job control, so
    the child shares bash's group) that is "bash" even while Codex is alive.
    do_exit then took the zombie-shell branch and typed a bare `exit` into
    Codex (2026-09-07, SandyTuring on WSL2). Walk the pane's descendants
    instead of trusting the leader's name.
    """
    if ps_output is None:
        pid_r = _tmux_run(['display-message', '-t', session, '-p', '#{pane_pid}'], capture_output=True, text=True)
        try:
            pane_pid = int(pid_r.stdout.strip())
        except ValueError:
            return ""
        ps_r = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True)
        ps_output = ps_r.stdout
        root = pane_pid
    else:
        root = None
    children: dict[int, list[tuple[int, str]]] = {}
    for line in ps_output.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        try:
            pid, ppid = int(parts[0]), int(parts[1])
        except ValueError:
            continue
        children.setdefault(ppid, []).append((pid, os.path.basename(parts[2]).lower()))
    if root is None:
        # Test entry point: the pane pid is the first line's pid.
        first = ps_output.strip().splitlines()[0].split(None, 2)
        root = int(first[0])
    queue = [root]
    seen = set()
    while queue:
        pid = queue.pop()
        if pid in seen:
            continue
        seen.add(pid)
        for child_pid, comm in children.get(pid, []):
            if comm in _AGENT_PROCESS_NAMES:
                return comm
            queue.append(child_pid)
    return ""


def do_exit(session: str, *, history_session_id=_TOOLS_UNSET, expected_start=_TOOLS_UNSET) -> dict:
    if history_session_id is _TOOLS_UNSET:
        try:
            return _do_exit(session, **({"expected_start": expected_start} if expected_start is not _TOOLS_UNSET else {}))
        except RuntimeError as exc:
            # Abort the action. Missing process or environment evidence is not a safe default.
            if str(exc) != "TMUX_TARGET_UNAVAILABLE":
                raise
            return {"ok": False, "error": str(exc)}
    if not isinstance(session, str) or not _valid(session) or session.startswith(("warm-", "pending-")):
        return {"ok": False, "error": "Invalid or protected session"}
    try:
        with _child_resume_module().tools_change_lock(pathlib.Path(RUNTIME_DIR), session):
            sessions = tmux_state()
            live = sessions.get(session)
            if not live or not re.fullmatch(r"\$\d+", live.get("session_id", "")):
                return {"ok": False, "error": _PERMISSION_HISTORY_UNVERIFIED}
            program, provider, _state, record, saved, _cwd = _permission_resume_material(
                session, history_session_id, live=live)
            result = _do_exit(session, sessions=sessions, verified_program=program,
                              **({"expected_start": expected_start} if expected_start is not _TOOLS_UNSET else {}))
            if (result.get("ok") and provider == "claude" and saved.get("launch_id") == _CLAUDE_DEFAULT_LAUNCH
                    and not os.path.lexists(record)):
                policy = _claude_chrome_policy_module()
                candidate = {**saved, "version": policy.RESUME_TOOLS_VERSION, "agent_name": session, "session_id": history_session_id,
                             "launch_id": _CLAUDE_DEFAULT_LAUNCH + secrets.token_hex(12)}
                policy._write(str(record), candidate)
            return result
    except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"ok": False, "error": str(exc)}


_EXIT_REFUSAL_LOCK = threading.Lock()
_EXIT_REFUSAL_HISTORY = 3
_EXIT_REFUSAL_FRAME_BYTES = 512 * 1024


def _write_pane_failure_frame(session, reason, frame, *, harness=None, log_label="Pane failure"):
    """Retain only local, private diagnostic frames beside the child state.

    The metadata stays small: the geometry a redacted replay fixture needs and
    the harness name. Free-text review fields do not go into this file.
    """
    if frame is None:
        logging.warning("%s session=%s reason=%s frame unavailable", log_label, session, reason)
        return
    children = Path(RUNTIME_DIR) / "child-agents"
    directory = children / f"{session}.exit-refusals"
    try:
        with _EXIT_REFUSAL_LOCK:
            for path in (children, directory):
                path.mkdir(mode=0o700, parents=path == children, exist_ok=True)
                info = path.lstat()
                if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise OSError("Exit diagnostic directory is not private")
            captured = frame["ansi"].encode("utf-8", "replace")
            metadata = {key: value for key, value in frame.items() if key != "ansi"}
            metadata.update(reason=reason, truncated=len(captured) > _EXIT_REFUSAL_FRAME_BYTES,
                            harness=harness, redaction="full-private")
            with tempfile.NamedTemporaryFile(dir=directory, prefix=f"{time.time_ns():020d}-",
                                             suffix=".ansi", delete=False) as evidence:
                evidence.write(json.dumps(metadata).encode("utf-8") + b"\n")
                evidence.write(captured[:_EXIT_REFUSAL_FRAME_BYTES])
                path = Path(evidence.name)
            previous = sorted(directory.glob("*.ansi"), reverse=True)
            for expired in previous[_EXIT_REFUSAL_HISTORY:]:
                expired.unlink(missing_ok=True)
    except OSError as exc:
        logging.warning("%s session=%s reason=%s frame unavailable: %s", log_label, session, reason, exc)
    else:
        logging.warning("%s session=%s reason=%s frame=%s", log_label, session, reason, path)


# The historical name stays as the exit-specific entry point.
def _write_exit_refusal_frame(session, reason, frame, *, harness=None):
    return _write_pane_failure_frame(session, reason, frame, harness=harness,
                                     log_label="Exit refused")


def _do_exit(session: str, *, sessions=None, verified_program=None, expected_start=_TOOLS_UNSET) -> dict:
    """running/finished エージェントに `/exit` を送り、Claude を graceful exit させる。

    安全弁:
      - session 名 _valid() 必須、warm-*/pending-* は拒否
      - build_agents() の category を信頼源に running/finished のみ許可（gone は拒否）
      - _has_session() で tmux session が実在することを確認
      - attached=True は拒否せず、actions に警告を含める
    """
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    if session.startswith("warm-") or session.startswith("pending-"):
        return {"ok": False, "error": "warmup/pending sessions are protected"}

    target = None
    try:
        target = lookup_agent(session) if sessions is None else lookup_agent(session, sessions=sessions)
    except Exception as e:
        return {"ok": False, "error": f"failed to enumerate agents: {e}"}
    if target is None:
        return {"ok": False, "error": f"agent '{session}' not found"}
    if target["category"] not in ("agent", "finished"):
        return {"ok": False,
                "error": f"agent '{session}' category={target['category']} "
                         "- only running/finished are exitable",
                "category": target.get("category")}
    if expected_start is not _TOOLS_UNSET and sessions is None:
        sessions = tmux_state()
        if session not in sessions or not re.fullmatch(r"\$\d+", sessions[session].get("session_id", "")):
            return {"ok": False, "error": "The session launch changed. Choose Exit again"}
    selector = session
    if verified_program is not None and target.get("program") != verified_program:
        return {"ok": False, "error": "The agent's provider changed before exit"}
    if sessions is None:
        if not _has_session(session):
            return {"ok": False, "error": f"tmux session '{session}' not found"}
    else:
        live = sessions[session]
        selector = live["session_id"]
    target_format = "#{session_name}|#{session_created}|#{pid}|#{pane_id}"
    def observed_target():
        return _tmux(["display-message", "-t", selector, "-p", target_format]).strip()

    actions = []
    if target.get("attached"):
        actions.append("warn-attached")

    # Delegated Antigravity children are non-interactive stream-json runners.
    # Sending `/exit` to their pane cannot reach the provider safely. Re-read
    # the process tree now (not the 4.5s dashboard cache), signal only the
    # measured `agy` PID, and leave the bash runner alive so it can report,
    # release reservations, retire the child, and clean transient state.
    program = verified_program or _agent_program(session)
    def same_launch():
        return expected_start is _TOOLS_UNSET or _expected_action_launch(
            session, expected_start, target.get("program") or program)
    if not same_launch():
        return {"ok": False, "error": "The session launch changed. Choose Exit again"}
    if (
        target["category"] == "agent"
        and program.startswith("antigravity")
        and _tmux_session_env(session, "AGENTSTACK_RESERVED_IDENTITY") == "1"
        and _tmux_session_env(session, "AGENTSTACK_GEMINI_INTERACTIVE") != "1"
    ):
        provider_pid = _fresh_agent_process_pid(session, program)
        if provider_pid is None or not same_launch():
            return {
                "ok": False,
                "error": "Antigravity process could not be revalidated; refusing to signal",
            }
        try:
            _PROCESS_API['request_provider_exit'](send=None,
                interrupt=lambda signum: os.kill(provider_pid, signum),
                delegated_antigravity=True)
        except ProcessLookupError:
            return {
                "ok": False,
                "error": "Antigravity process exited before the interrupt could be sent",
            }
        except OSError as exc:
            return {"ok": False, "error": f"Antigravity interrupt failed: {exc}"}
        actions.extend(["provider-headless:antigravity", "interrupt-sent"])
        return {"ok": True, "session": session, "actions": actions}

    observed = observed_target()
    fields = observed.split("|")
    if (len(fields) != 4 or fields[0] != session or not all(field.isdigit() for field in fields[1:3])
            or not re.fullmatch(r"%\d+", fields[3])
            or sessions is not None and fields[1:3] != [str(live["created"]), str(live["server_pid"])]):
        return {"ok": False, "error": "The agent's tmux session changed before exit"}
    pane = fields[3]

    # pane で動いているプロセスを確認
    # Claude Code は Python プロセス → "Python" / シェルゾンビは "zsh"/"bash" 等
    _SHELL_PROCS = {"zsh", "bash", "sh", "fish", "csh", "tcsh", "dash"}
    pane_cmd_r = _tmux_run(['display-message', '-t', pane, '-p', '#{pane_current_command}'], capture_output=True, text=True)
    pane_cmd = pane_cmd_r.stdout.strip().lower()

    # build_agents() resolves Codex liveness from the shared process snapshot
    # (#19), so a measured Codex husk arrives here as "finished". Claude is
    # still classified from pane_current_command plus the title glyph, and on
    # macOS every Claude session is `zsh > claude` (the pane leader is the
    # shell), so a Claude whose title carries no glyph is "finished" while its
    # REPL is alive. The descendant walk keeps those wrapped agents eligible.
    agent_proc = ""
    if pane_cmd in _SHELL_PROCS and target["category"] == "finished":
        agent_proc = _pane_agent_process(pane)
        if agent_proc:
            actions.append(f"wrapper-shell:{pane_cmd}>{agent_proc}")

    if pane_cmd in _SHELL_PROCS and target["category"] == "finished" and not agent_proc:
        return {"ok": False, "error": "The agent has already exited. Close the remaining shell from its terminal."}
    interrupt_key = None
    if verified_program in harness_runtime.HARNESSES:
        interrupt_key = "C-c" if program == "hermes" else "Escape"
    tmux_api = _runtime_tmux_api()
    error, interrupted = tmux_api['submit_terminal_exit'](
        lambda *args, **kwargs: _tmux_run(list(args), timeout=3, capture_output=True, text=True, **kwargs),
        lambda: observed_target() == observed and same_launch(), pane, interrupt_key=interrupt_key,
        activity=lambda screen: harness_activity.parse_activity(screen, program),
        on_refusal=lambda reason, frame: _write_exit_refusal_frame(
            session, reason, frame, harness=program))
    if error:
        if (program.startswith("antigravity")
                and error == tmux_api['EXIT_INPUT_UNCONFIRMED']):
            quota_capture = _tmux_run(
                ['capture-pane', '-p', '-t', pane],
                timeout=3, capture_output=True, text=True,
            )
            if (quota_capture.returncode == 0
                    and terminal_state.agy_quota_limit(quota_capture.stdout or "") is not None):
                provider_pid = _fresh_agent_process_pid(session, program)
                if provider_pid is None or observed_target() != observed or not same_launch():
                    return {
                        "ok": False,
                        "error": "Antigravity process could not be revalidated; refusing to signal",
                    }
                try:
                    os.kill(provider_pid, signal.SIGTERM)
                except ProcessLookupError:
                    return {
                        "ok": False,
                        "error": "Antigravity process exited before the terminate signal could be sent",
                    }
                except OSError as exc:
                    return {"ok": False, "error": f"Antigravity terminate failed: {exc}"}
                actions.extend(["quota-limit", "terminate-sent"])
                return {"ok": True, "session": session, "actions": actions}
        return {"ok": False, "error": error}
    if interrupted:
        actions.append("interrupted")
    actions.append("exit-sent")
    return {"ok": True, "session": session, "actions": actions}


# --------------------------------------------------------------------------- #
# Mail health (notify-daemon + watcher 可観測性)
# --------------------------------------------------------------------------- #
NOTIFY_STATE_FILE = os.path.join(RUNTIME_DIR, "notify-state.json")
SIGNAL_PROJECTS_DIR = os.path.join(SIGNALS_DIR, "projects")
_MAIL_HEALTH_CACHE: dict = {"ts": 0.0, "data": None}


def _slugify_project_key(project_key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", project_key.lower()).strip("-")


def _signal_agent_dirs() -> list[str]:
    project_key = _project_key()
    if project_key:
        return [os.path.join(SIGNAL_PROJECTS_DIR,
                             _slugify_project_key(project_key), "agents")]
    try:
        return [
            os.path.join(entry.path, "agents")
            for entry in os.scandir(SIGNAL_PROJECTS_DIR)
            if entry.is_dir()
        ]
    except OSError:
        return []


def _pidfile_process_running(
    pidfile: str,
    expected_command_marker: str,
    heartbeat_file: str = "",
) -> tuple[bool, int | None]:
    try:
        with open(pidfile, encoding="utf-8") as handle:
            pid = int(handle.readline().strip())
    except (OSError, ValueError):
        return False, None
    if pid <= 1:
        return False, None
    try:
        os.kill(pid, 0)
    except (OSError, ProcessLookupError):
        return False, None

    command = ""
    proc_cmdline = f"/proc/{pid}/cmdline"
    try:
        with open(proc_cmdline, "rb") as handle:
            command = handle.read(65536).replace(b"\0", b" ").decode(
                "utf-8", errors="replace"
            )
    except OSError:
        try:
            process = subprocess.run(
                ["ps", "-p", str(pid), "-o", "command="],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if process.returncode == 0:
                command = process.stdout
        except Exception:
            command = ""
    if command:
        if expected_command_marker not in command:
            return False, None
    else:
        try:
            heartbeat_age = time.time() - os.path.getmtime(heartbeat_file)
        except OSError:
            return False, None
        if heartbeat_age < 0 or heartbeat_age > 45:
            return False, None
    return True, pid


def _launchctl_job_running(label: str) -> bool:
    try:
        process = subprocess.run(
            ["launchctl", "list", label],
            capture_output=True,
            text=True,
            timeout=3,
        )
        match = re.search(r'"?PID"?\s*=\s*(\d+)', process.stdout)
        return (
            process.returncode == 0
            and match is not None
            and int(match.group(1)) > 1
        )
    except Exception:
        return False


def _systemd_user_unit_running(unit: str) -> bool:
    """True when `systemctl --user is-active <unit>` reports active (Linux)."""
    if sys.platform != "linux":
        return False
    try:
        process = subprocess.run(
            ["systemctl", "--user", "is-active", unit],
            capture_output=True,
            text=True,
            timeout=3,
        )
        return process.returncode == 0 and process.stdout.strip() == "active"
    except Exception:
        return False


def mail_watcher_health() -> dict:
    now = time.time()
    cached = _MAIL_HEALTH_CACHE["data"]
    if cached is not None and now - _MAIL_HEALTH_CACHE["ts"] < 5:
        return cached

    result: dict = {
        "ok": True,
        "ts": int(now),
        "last_success_ts": None,
        "last_success_age_s": None,
        "recent_results": {},
        "signal_count": 0,
        "daemon_running": False,
        "watcher_running": False,
        "watcher_mode": None,
        "watcher_pid": None,
        "status": "unknown",
    }

    state = mail_signals.read_notification_state(NOTIFY_STATE_FILE)
    result.update(mail_signals.notification_state_stats(NOTIFY_STATE_FILE, state))
    latest_success = 0
    counts: dict[str, int] = {}
    cutoff = now - 600
    for entry in state.values():
        if not isinstance(entry, dict):
            continue
        lr = entry.get("last_result", "")
        la = entry.get("last_attempt_epoch", 0) or 0
        if la >= cutoff:
            counts[lr] = counts.get(lr, 0) + 1
        ls = entry.get("last_success_epoch", 0) or 0
        if ls > latest_success:
            latest_success = ls
    result["recent_results"] = counts
    if latest_success:
        result["last_success_ts"] = latest_success
        result["last_success_age_s"] = int(now - latest_success)

    agent_dirs = _signal_agent_dirs()
    signals = mail_signals.inventory(agent_dirs)
    result.update(mail_signals.counts(agent_dirs, RUNTIME_DIR, now, notification_state=state,
                                      signals=signals, read_receipt=_mail_read))
    result["stuck_recipients"] = sorted({signal.agent for _, signal, _, _
                                         in _live_stuck_mail_drafts(signals, state, now)})

    # 配送本体は mail-watcher に統合。GUI launchd domain が使えない環境でも
    # watcher 自身が持つ pidfile と command line を照合して実プロセスを判定する。
    watcher_launchd = _launchctl_job_running(MAIL_WATCHER_LABEL)
    watcher_systemd = _systemd_user_unit_running(f"{MAIL_WATCHER_LABEL}.service")
    watcher_pidfile, watcher_pid = _pidfile_process_running(
        MAIL_WATCHER_PIDFILE,
        "watch_agent_mail_signals.sh",
        MAIL_WATCHER_HEARTBEAT,
    )
    result["watcher_running"] = watcher_launchd or watcher_systemd or watcher_pidfile
    if watcher_launchd:
        result["watcher_mode"] = "launchd"
    elif watcher_systemd:
        result["watcher_mode"] = "systemd-user"
    elif watcher_pidfile:
        result["watcher_mode"] = "pidfile"
        result["watcher_pid"] = watcher_pid
    result["daemon_running"] = _launchctl_job_running(NOTIFY_DAEMON_LABEL)

    age = result.get("last_success_age_s")
    signals = result["actionable_signal_count"]
    watcher = result["watcher_running"]
    # red:    watcher 不在 / 生きている宛先・直近24時間の signal 大量滞留 (>50)
    # session 不在が確認できた古い signal だけを分ける。測定失敗や headless は除外しない。
    # yellow: watcher 生存だが pending signal が捌けていない (滞留 + 直近配送なし
    #         = 配送が遅れている兆候)。通知状態ファイルが上限の 2 倍に達した
    #         場合も yellow: 整理が追いつかず、毎回の書き込みが重くなっている。
    # green:  それ以外。watcher 生存かつ (backlog 無し or 直近配送あり)。トラフィック
    #         が無いだけの健全 idle も green とし、誤警報 (健全なのに yellow) を防ぐ。
    if not watcher or signals > 50:
        result["status"] = "red"
    elif (result["stuck_recipients"] or result["blocked_recipients"]
          or result["stalled_recipients"]
          or result["notification_state_over_limit"]
          or signals > 0 and (age is None or age > 120)):
        result["status"] = "yellow"
    else:
        result["status"] = "green"

    _MAIL_HEALTH_CACHE.update(ts=now, data=result)
    return result


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #
def is_public_static(path):
    if path == "/assets/deepseek.svg" and not _dsh_enabled():
        return False
    return path == '/' or path in THEME_ASSETS


def _screen_http():
    try:
        from dashboard import screen_http
    except ModuleNotFoundError:
        import screen_http
    return screen_http


_PEER_SNAPSHOT_TTL = 3.0
_PEER_TIMEOUT_GRACE = 10.0
_PEER_SNAPSHOT_TIMEOUT = 1.5
_PEER_SNAPSHOT_OVERALL_TIMEOUT = 1.8
_PEER_OPERATION_TIMEOUT = 8.0
_PEER_FAILURE_COOLDOWN_BASE = 15.0
_PEER_FAILURE_COOLDOWN_MAX = 60.0
_PEER_SNAPSHOT_MAX_BYTES = 4 * 1024 * 1024
_PEER_CACHE_MAX_ENTRIES = 256
_PEER_RELAY_TIMEOUT = 15.0
_PEER_MACHINE_RESOURCE_TIMEOUT = 5.0
# The launch itself runs the desktop readiness checks; only the spawn family
# gets the longer wait. A dropped answer is recovered with the receipt.
_PEER_RELAY_SPAWN_TIMEOUT = 100.0
_PEER_RELAY_SPAWN_PATHS = frozenset({
    "/view/spawn",
    "/view/spawn/dirs",
    "/view/spawn/dir-search",
    "/view/spawn/status",
})
_PEER_RELAY_PREFIX = "/api/peer-relay/"
_PEER_RELAY_MAX_POST_BYTES = 12 * 1024 * 1024
_PEER_RELAY_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
# The other computer chooses the Content-Type of what it returns. Only types a
# route really serves get through, so a peer cannot hand this origin a page or
# a script. Every route may answer JSON (its results and errors).
_PEER_RELAY_RASTER_TYPES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})
_PEER_RELAY_ROUTE_TYPES = {
    "/view/portrait": _PEER_RELAY_RASTER_TYPES,
    # A 416 answer carries application/octet-stream with an empty body.
    "/view/conversation/document-media": _PEER_RELAY_RASTER_TYPES | {
        "application/pdf", "video/mp4", "video/quicktime", "video/webm", "application/octet-stream",
    },
    "/reader-pane": frozenset({"text/html"}),
}
# Applies to this origin only. The phone relay re-serves these bodies under
# its own per-page policy (pane, media or default) and ignores this header.
_PEER_RELAY_RESPONSE_CSP = "sandbox; default-src 'none'"


def _peer_relay_content_type_allowed(relay_path: str, content_type: str) -> bool:
    media_type = content_type.split(";", 1)[0].strip().lower()
    return media_type == "application/json" or media_type in _PEER_RELAY_ROUTE_TYPES.get(relay_path, ())


_PEER_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_PEER_MACHINE_RESOURCE_PATHS = {machine_resources.GET_PATH, machine_resources.CLOSE_PATH}
_PEER_RELAY_ALLOWED_GET_PATHS = frozenset({
    machine_resources.GET_PATH,
    "/api/edge-messages",
    "/view/history",
    "/view/mail",
    "/view/stickers",
    "/view/message",
    "/view/conversation",
    "/view/conversation/preview",
    "/view/conversation/diff",
    "/view/conversation/detail",
    "/view/conversation/document-media",
    "/view/terminal",
    "/view/portrait",
    "/reader-pane",
    "/view/spawn",
    "/view/spawn/dirs",
    "/view/spawn/dir-search",
    "/view/spawn/status",
})
_PEER_RELAY_ALLOWED_POST_PATHS = frozenset({
    machine_resources.CLOSE_PATH,
    "/api/agent-role",
    "/view/conversation/document",
    "/view/conversation/path",
    "/view/terminal/targets",
    "/view/terminal/preview",
    "/view/terminal/prepare",
    "/view/terminal/commit",
    "/view/terminal/cancel",
    "/view/terminal/status",
    "/view/terminal/image",
    "/view/terminal/file",
    "/view/terminal/keys",
    "/view/terminal/interrupt",
    "/view/terminal/steer",
    "/view/terminal/queue",
    "/view/terminal/approve",
    "/view/terminal/answer",
    "/view/stickers/reply",
    "/view/stickers/dismiss",
    "/view/terminal/escape",
    "/view/terminal/session",
    "/view/spawn",
})
_INSTANCE_IDENTITY_HEADER = "X-ORRERY-Mobile-Instance-Identity"
_INSTANCE_IDENTITY_POST_PATHS = frozenset({
    "/view/terminal/targets",
    "/view/terminal/preview",
    "/view/terminal/prepare",
    "/view/terminal/commit",
    "/view/terminal/cancel",
    "/view/terminal/status",
    "/view/terminal/image",
    "/view/terminal/file",
    "/view/terminal/keys",
    "/view/terminal/interrupt",
    "/view/terminal/queue",
})


def _instance_identity_allowed(method: str, relay_path: str) -> bool:
    method_upper = method.upper() if isinstance(method, str) else ""
    return (
        (method_upper == "GET" and relay_path == "/view/terminal")
        or (method_upper == "POST" and relay_path in _INSTANCE_IDENTITY_POST_PATHS)
    )
_PEER_STYLE_PALETTE = (
    ("◆", "diamond", "solid", "local", "#f2b65a"),
    ("▲", "triangle", "dashed", "peer-a", "#68b6d6"),
    ("●", "circle", "dotted", "peer-b", "#b48ef0"),
    ("■", "square", "double", "peer-c", "#63c98a"),
    ("⬢", "hexagon", "dashed", "peer-d", "#e87f9a"),
)
_PEER_STYLE_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_PEER_STYLE_MAX_EMOJI_LEN = 16
_PEER_STYLE_MAX_BODY_BYTES = 4096
_PEER_STYLE_WRITE_LOCK = threading.Lock()
_PEER_SNAPSHOT_LOCK = threading.Lock()
_PEER_CREATED_AT_LOCK = threading.Lock()
_PEER_SNAPSHOT_CACHE: dict[tuple[str, str, str], dict] = {}
_PEER_SNAPSHOT_INFLIGHT: dict[tuple[str, str, str], Future] = {}
_PEER_SNAPSHOT_DEADLINE = threading.local()
_PEER_LAST_LIVE_ROSTER: dict[str, dict] = {}


def _is_loopback_client(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
        if getattr(ip, "ipv4_mapped", None) is not None:
            return ip.ipv4_mapped.is_loopback
        return ip.is_loopback
    except ValueError:
        return False


def _default_machine_style_for_index(idx: int) -> dict:
    slot = int(idx) % len(_PEER_STYLE_PALETTE)
    glyph, glyph_id, pattern_id, tone_token, color = _PEER_STYLE_PALETTE[slot]
    return {
        "glyph": glyph,
        "glyph_id": glyph_id,
        "emoji": None,
        "color": color,
        "tone_token": tone_token,
        "pattern_id": pattern_id,
        "custom": False,
    }


def _default_machine_style(label: str, *, order_index: int | None = None) -> dict:
    if order_index is not None:
        return _default_machine_style_for_index(order_index)
    canonical = str(label or "").strip().lower()
    idx = hashlib.sha256(canonical.encode("utf-8")).digest()[0] % len(_PEER_STYLE_PALETTE)
    return _default_machine_style_for_index(idx)


def _compute_machine_order_indices(created_at_by_label: dict) -> dict[str, int]:
    if not created_at_by_label:
        return {}
    entries: list[tuple[int, str, str]] = []
    for raw_label, raw_ts in created_at_by_label.items():
        label = str(raw_label or "").strip()
        if not label or type(raw_ts) is not int or raw_ts < 0:
            return {}
        entries.append((raw_ts, label.lower(), raw_label))
    entries.sort(key=lambda item: (item[0], item[1]))
    return {orig_label: idx for idx, (_, _, orig_label) in enumerate(entries)}


def _parse_peer_created_at(raw) -> int | None:
    if type(raw) is int and raw >= 0:
        return raw
    return None


def _validate_machine_style_emoji(raw) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "emoji must be a string or null"
    if raw == "":
        return None, None
    if any(
        ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F or 0xD800 <= ord(c) <= 0xDFFF or c in "\u2028\u2029"
        for c in raw
    ):
        return None, "emoji must not contain control characters or newlines"
    val = raw.strip(" ")
    if not val:
        return None, None
    if any(c.isspace() for c in val):
        return None, "emoji must not contain whitespace"
    if "<" in val or ">" in val:
        return None, "emoji must not contain HTML angle brackets"
    if len(val) > _PEER_STYLE_MAX_EMOJI_LEN:
        return None, f"emoji must be at most {_PEER_STYLE_MAX_EMOJI_LEN} characters"
    return val, None


def _validate_machine_style_color(raw) -> tuple[str | None, str | None]:
    if raw is None:
        return None, None
    if not isinstance(raw, str):
        return None, "color must be a string or null"
    if raw == "":
        return None, None
    if any(ord(c) < 0x20 or 0x7F <= ord(c) <= 0x9F for c in raw):
        return None, "color must not contain control characters"
    val = raw.strip(" ")
    if not val:
        return None, None
    if not _PEER_STYLE_HEX_RE.fullmatch(val):
        return None, "color must be a 6-digit hex color (#rrggbb)"
    return val.lower(), None


def _parse_peer_colors(raw, peer_labels: set[str]) -> dict[str, str]:
    """Keep only valid local color overrides for configured peers."""
    if not isinstance(raw, dict):
        return {}
    colors: dict[str, str] = {}
    for raw_label, raw_color in raw.items():
        label = str(raw_label or "").strip()
        if label not in peer_labels:
            continue
        color, color_err = _validate_machine_style_color(raw_color)
        if color_err is None and color is not None:
            colors[label] = color
    return colors


def _resolve_machine_style(label: str, raw_style=None, *, auto_style=None, order_index: int | None = None) -> dict:
    auto = dict(auto_style) if isinstance(auto_style, dict) else _default_machine_style(label, order_index=order_index)
    emoji = None
    color = None
    raw_custom = None
    if isinstance(raw_style, dict):
        parsed_emoji, emoji_err = _validate_machine_style_emoji(raw_style.get("emoji"))
        if emoji_err is None:
            emoji = parsed_emoji
        parsed_color, color_err = _validate_machine_style_color(raw_style.get("color"))
        if color_err is None:
            color = parsed_color
        raw_custom = raw_style.get("custom")
    if raw_custom is False and emoji is None:
        color = None
    custom = bool(
        emoji is not None
        or (color is not None and (color != auto["color"] or raw_custom is not False))
    )
    return {
        "glyph": emoji if emoji is not None else auto["glyph"],
        "glyph_id": "emoji" if emoji is not None else auto["glyph_id"],
        "emoji": emoji,
        "color": color if color is not None else auto["color"],
        "tone_token": auto["tone_token"],
        "pattern_id": auto["pattern_id"],
        "custom": custom,
    }


def _sanitize_peer_relay_header(raw: str | None, *, max_len: int = 256) -> str | None:
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > max_len:
        return None
    if not all(0x20 <= ord(c) < 0x7F for c in val):
        return None
    return val


def _validate_peer_relay_target(method: str, raw_target: str) -> tuple[str, str] | None:
    method_upper = method.upper() if isinstance(method, str) else ""
    if method_upper not in {"GET", "HEAD", "POST"}:
        return None
    if not isinstance(raw_target, str) or not raw_target.startswith("/"):
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_target) or "#" in raw_target or "\\" in raw_target:
        return None
    lowered = raw_target.lower()
    if "//" in raw_target or ".." in raw_target or any(
        tok in lowered for tok in ("%2e", "%2f", "%5c", "%00", "%0d", "%0a")
    ):
        return None
    path, sep, query = raw_target.partition("?")
    if path == "/view/stickers" and (method_upper != "GET" or
            (sep and not re.fullmatch(r"before=[1-9][0-9]{0,17}", query))):
        return None
    if "%" in path:
        return None
    if method_upper in {"GET", "HEAD"}:
        if path == machine_resources.GET_PATH and (sep or method_upper != "GET"):
            return None
        if path not in _PEER_RELAY_ALLOWED_GET_PATHS:
            return None
        return path, (f"{path}?{query}" if sep else path)
    if sep or path not in _PEER_RELAY_ALLOWED_POST_PATHS:
        return None
    return path, path


def _parse_peer_relay_request(method: str, raw_request_target: str) -> tuple[str, str, str] | None:
    if not isinstance(raw_request_target, str) or not raw_request_target.startswith(_PEER_RELAY_PREFIX):
        return None
    rest = raw_request_target[len(_PEER_RELAY_PREFIX):]
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in rest) or "#" in rest or "\\" in rest:
        return None
    peer_label, sep, tail_rest = rest.partition("/")
    if not sep or not _PEER_LABEL_RE.fullmatch(peer_label) or ".." in peer_label:
        return None
    validated = _validate_peer_relay_target(method, "/" + tail_rest)
    if validated is None:
        return None
    relay_path, target = validated
    return peer_label, relay_path, target


class _PeerSnapshotError(Exception):
    def __init__(self, status: int, message: str = "", *, code: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code


def _resolve_peer_path(raw, base_dir: Path) -> Path | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw.strip()).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def _pem_sha256_stdlib(cert_path: Path) -> str:
    pem = cert_path.read_text(encoding="ascii")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def _load_peer_snapshot_config() -> dict | None:
    env_cfg = (os.environ.get("AGENTSTACK_MAIL_PEER_CONFIG") or "").strip()
    if env_cfg:
        cfg_path: Path | None = Path(env_cfg).expanduser()
    else:
        db_path = DB_PATH or _resolve_mail_db()
        cfg_path = (Path(db_path).parent / "peer-mail.json") if db_path else None
    if cfg_path is None or not cfg_path.is_file():
        return None
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    enabled = data.get("enabled", True if env_cfg else False)
    if enabled is not True:
        return None
    base_dir = cfg_path.parent
    self_label = str(data.get("self_label") or "").strip()
    cert_path = _resolve_peer_path(data.get("tls_cert_path"), base_dir)
    key_path = _resolve_peer_path(data.get("tls_key_path"), base_dir)
    if not self_label or cert_path is None or key_path is None or not cert_path.is_file() or not key_path.is_file():
        return None
    raw_peers = data.get("peers")
    if raw_peers is None:
        raw_peers = {}
    if not isinstance(raw_peers, dict):
        return None
    peers: dict[str, dict] = {}
    for raw_label, entry in raw_peers.items():
        label = str(raw_label or "").strip()
        if not label or label.lower() == self_label.lower() or not isinstance(entry, dict):
            continue
        base_url = str(entry.get("base_url") or "").strip().rstrip("/")
        parsed = urlparse(base_url)
        if parsed.scheme != "https" or not parsed.hostname:
            continue
        ca_path = _resolve_peer_path(entry.get("ca_cert_path"), base_dir)
        if ca_path is None or not ca_path.is_file():
            continue
        raw_sha = entry.get("cert_sha256")
        if raw_sha is None or (isinstance(raw_sha, str) and not raw_sha.strip()):
            # Omitted pin: derive it from the CA certificate, as before.
            try:
                fp = _pem_sha256_stdlib(ca_path)
            except Exception:
                continue
        else:
            # A written pin is authoritative. Match the Mail-side check: an
            # invalid value makes this peer unusable instead of being silently
            # replaced by a fingerprint of the certificate file.
            if not isinstance(raw_sha, str):
                continue
            fp = raw_sha.strip().lower()
            if len(fp) != 64 or any(c not in "0123456789abcdef" for c in fp):
                continue
        peers[label] = {"label": label, "base_url": base_url, "ca_cert_path": str(ca_path), "cert_sha256": fp}
    created_at = _parse_peer_created_at(data.get("created_at"))
    if created_at is None:
        try:
            created_at = int(cfg_path.stat().st_mtime)
        except OSError:
            created_at = None
    raw_machine_style = dict(data.get("machine_style")) if isinstance(data.get("machine_style"), dict) else None
    return {
        "config_path": str(cfg_path),
        "self_label": self_label,
        "tls_cert_path": str(cert_path),
        "tls_key_path": str(key_path),
        "raw_machine_style": raw_machine_style,
        "machine_style": _resolve_machine_style(self_label, raw_machine_style),
        "created_at": created_at,
        "peers": peers,
        "peer_colors": _parse_peer_colors(data.get("peer_colors"), set(peers)),
    }


def _peer_path_sig(raw_path) -> tuple[str, int | None]:
    path_str = str(raw_path or "")
    if not path_str:
        return ("", None)
    try:
        return (path_str, os.stat(path_str).st_mtime_ns)
    except OSError:
        return (path_str, None)


def _peer_cache_key(cfg: dict, peer: dict) -> tuple:
    return (
        str(peer.get("base_url") or ""),
        str(peer.get("cert_sha256") or ""),
        str(peer.get("label") or "").lower(),
        _peer_path_sig(peer.get("ca_cert_path")),
        _peer_path_sig(cfg.get("tls_cert_path")),
        _peer_path_sig(cfg.get("tls_key_path")),
    )


def _connect_peer_with_deadline(
    host: str,
    port: int,
    deadline: float,
    source_address=None,
) -> socket.socket:
    last_err: OSError | None = None
    for family, socktype, proto, _canon, addr in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("peer request deadline elapsed")
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(left)
            if source_address is not None:
                sock.bind(source_address)
            sock.connect(addr)
            return sock
        except OSError as exc:
            last_err = exc
            sock.close()
    if last_err is not None:
        raise last_err
    raise OSError("no address resolved")


class _DeadlinePeerSocketReader(io.RawIOBase):
    """Bound peer wire response (headers, chunk framing, error bodies, and body) to one deadline."""

    def __init__(self, sock: socket.socket, deadline: float, max_wire_bytes: int) -> None:
        self._sock = sock
        self._deadline = deadline
        self._remaining_bytes = max_wire_bytes

    def makefile(self, mode: str):
        return io.BufferedReader(self)

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("peer request deadline elapsed")
        if self._remaining_bytes <= 0:
            raise _PeerSnapshotError(502, "peer snapshot response too large")
        self._sock.settimeout(left)
        count = self._sock.recv_into(buffer, min(len(buffer), self._remaining_bytes))
        self._remaining_bytes -= count
        return count


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection enforcing one total deadline across DNS/connect, TLS, and send."""

    def __init__(self, host: str, port: int, *, context: ssl.SSLContext, deadline: float) -> None:
        super().__init__(host, port, context=context, timeout=max(1e-6, deadline - time.monotonic()))
        self._deadline = deadline

    def _remaining(self) -> float:
        rem = self._deadline - time.monotonic()
        if rem <= 0:
            raise TimeoutError("peer request deadline elapsed")
        return rem

    def connect(self) -> None:
        sock = _connect_peer_with_deadline(self.host, self.port, self._deadline, self.source_address)
        try:
            sock.settimeout(self._remaining())
            server_hostname = self._tunnel_host if self._tunnel_host else self.host
            self.sock = self._context.wrap_socket(sock, server_hostname=server_hostname)
        except Exception:
            sock.close()
            raise


def _mtls_get_peer_json(cfg: dict, peer: dict, timeout: float, path: str) -> dict:
    limit = float(timeout)
    if limit <= 0:
        raise TimeoutError("peer request deadline elapsed")
    deadline = time.monotonic() + limit
    parsed = urlparse(peer["base_url"])
    ctx = ssl.create_default_context(cafile=peer["ca_cert_path"])
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cfg["tls_cert_path"], keyfile=cfg["tls_key_path"])
    if time.monotonic() >= deadline:
        raise TimeoutError("peer request deadline elapsed")
    conn = _DeadlineHTTPSConnection(parsed.hostname, parsed.port or 443, context=ctx, deadline=deadline)
    try:
        conn.connect()
        peer_der = conn.sock.getpeercert(binary_form=True) if conn.sock is not None else None
        if not peer_der or not hmac.compare_digest(hashlib.sha256(peer_der).hexdigest(), peer["cert_sha256"]):
            raise _PeerSnapshotError(403, "certificate fingerprint mismatch")
        if conn.sock is None:
            raise OSError("peer connection closed")
        conn.sock.settimeout(conn._remaining())
        conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        reader = _DeadlinePeerSocketReader(
            conn.sock, deadline, max_wire_bytes=_PEER_SNAPSHOT_MAX_BYTES + 65536
        )
        with http.client.HTTPResponse(reader, method="GET") as resp:
            resp.begin()
            if resp.status != 200:
                try:
                    error = json.loads(resp.read(4096))
                except (ValueError, TimeoutError):
                    error = None
                code = error.get("error") if isinstance(error, dict) else None
                raise _PeerSnapshotError(int(resp.status), f"HTTP {resp.status}", code=code)
            if resp.length is not None and resp.length > _PEER_SNAPSHOT_MAX_BYTES:
                raise _PeerSnapshotError(502, "peer snapshot response too large")
            raw = resp.read(_PEER_SNAPSHOT_MAX_BYTES + 1)
            if len(raw) > _PEER_SNAPSHOT_MAX_BYTES:
                raise _PeerSnapshotError(502, "peer snapshot response too large")
            if resp.length:
                raise http.client.IncompleteRead(raw, resp.length)
            if time.monotonic() >= deadline:
                raise TimeoutError("peer request deadline elapsed")
    finally:
        conn.close()
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("invalid JSON object")
    return data


def _mtls_get_peer_agents(cfg: dict, peer: dict, timeout: float) -> dict:
    return _mtls_get_peer_json(cfg, peer, timeout, "/v1/agents")


def _mtls_get_peer_recipient(cfg: dict, peer: dict, name: str) -> dict:
    return _mtls_get_peer_json(cfg, peer, _PEER_OPERATION_TIMEOUT, "/v1/recipient?" + urlencode({"name": name}))


def _resolve_peer_spawn_parent(name: str, label: str) -> tuple[tuple[str, int] | None, str | None]:
    cfg = _load_peer_snapshot_config()
    if cfg is None:
        return None, "remote parent requires Peer Mail configuration"
    peer = next((peer for key, peer in cfg["peers"].items() if key.lower() == label.lower()), None)
    if peer is None:
        return None, f"remote parent machine '{label}' is not a configured peer"
    try:
        # Display snapshots may fall back to cached agents while a peer is
        # offline. A launch needs an authenticated, observed roster instead.
        roster = _mtls_get_peer_agents(cfg, peer, _PEER_OPERATION_TIMEOUT)
        advertised = roster.get("machine_label")
        agents = roster.get("agents")
        if (not isinstance(advertised, str) or advertised.lower() != peer["label"].lower()
                or not isinstance(agents, list) or roster.get("roster_observed") is not True
                or roster.get("roster_stale") is not False):
            raise ValueError("peer roster is unverified or stale")
    except (OSError, http.client.HTTPException, ValueError, _PeerSnapshotError):
        return None, f"remote parent roster unavailable for machine '{label}'"
    visible = {
        agent["name"] for agent in agents
        if isinstance(agent, dict) and isinstance(agent.get("name"), str)
        and agent["name"].lower() == name.lower() and not agent.get("retired")
        and agent.get("category") != "retired" and agent.get("program") != "peer-mail"
    }
    address = f"{name}@{label}"
    missing = f"remote parent '{address}' was not found in the peer roster"
    if not visible:
        return None, missing
    unavailable = f"remote parent Mail lookup unavailable for '{address}'"
    try:
        recipient = _mtls_get_peer_recipient(cfg, peer, name)
        canonical_name = recipient.get("name")
        parent_id = recipient.get("id")
    except _PeerSnapshotError as exc:
        if exc.code in ("RECIPIENT_NOT_FOUND", "AGENT_RETIRED"):
            return None, f"remote parent '{address}' is not an active Mail recipient"
        if exc.code == "AMBIGUOUS_RECIPIENT":
            return None, f"remote parent Mail recipient '{address}' is ambiguous"
        if exc.status == 404:
            return None, f"remote parent Mail upgrade required on machine '{label}'"
        return None, unavailable
    except (OSError, http.client.HTTPException, ValueError):
        return None, unavailable
    if not isinstance(canonical_name, str) or canonical_name not in visible:
        return None, missing
    if type(parent_id) is not int or parent_id <= 0:
        return None, f"remote parent Mail upgrade required on machine '{label}'"
    if not any(isinstance(row, dict) and row.get("name") == canonical_name
               and str(row.get("mail_agent_id") or row.get("id")) == str(parent_id) for row in agents):
        return None, missing
    return (f"{canonical_name}@{peer['label']}", parent_id), None


def _with_peer_relay_deadline(timeout, request):
    """Bound the whole relay, including connect and incremental HTTP reads."""
    deadline = time.monotonic() + timeout
    result = Future()
    stream = None

    def connected(sock):
        nonlocal stream
        stream = sock
        if time.monotonic() >= deadline:
            raise TimeoutError("Peer relay deadline elapsed before sending")

    def run():
        try:
            result.set_result(request(connected))
        except Exception as exc:  # Deliver the transport's exception to the handler.
            result.set_exception(exc)

    threading.Thread(target=run, daemon=True).start()
    try:
        return result.result(timeout=max(0, deadline - time.monotonic()))
    except TimeoutError:
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.shutdown(socket.SHUT_RDWR)
        raise


def _connect_relay(cfg, peer, timeout):
    parsed = urlparse(peer["base_url"])
    ctx = ssl.create_default_context(cafile=peer["ca_cert_path"])
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=cfg["tls_cert_path"], keyfile=cfg["tls_key_path"])
    conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, context=ctx, timeout=timeout)
    try:
        conn.connect()
        peer_der = conn.sock.getpeercert(binary_form=True) if conn.sock is not None else None
        if not peer_der or not hmac.compare_digest(hashlib.sha256(peer_der).hexdigest(), peer["cert_sha256"]):
            raise _PeerSnapshotError(403, "certificate fingerprint mismatch")
        return conn
    except Exception:
        conn.close()
        raise


def _mtls_peer_relay(
    cfg: dict,
    peer: dict,
    method: str,
    target: str,
    relay_path: str,
    req_headers: dict[str, str],
    body_bytes: bytes | None,
    timeout: float,
    *,
    connected=None,
) -> tuple[int, str, bytes, list[tuple[str, str]], str | None]:
    conn = _connect_relay(cfg, peer, timeout)
    try:
        if connected is not None:
            connected(conn.sock)
        headers: dict[str, str] = {"Connection": "close"}
        if method == "POST":
            payload = body_bytes if body_bytes is not None else b""
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        else:
            payload = None
        for hdr in ("X-Orrery-Steer", "X-ORRERY-Mobile-Steer"):
            val = _sanitize_peer_relay_header(req_headers.get(hdr))
            if val is not None:
                headers[hdr] = val
        if _INSTANCE_IDENTITY_HEADER in req_headers:
            if req_headers[_INSTANCE_IDENTITY_HEADER] != "1" or not _instance_identity_allowed(method, relay_path):
                raise _PeerSnapshotError(400, "invalid_request")
            headers[_INSTANCE_IDENTITY_HEADER] = "1"
        if method in {"GET", "HEAD"} and relay_path == "/view/conversation/document-media":
            rng = _sanitize_peer_relay_header(req_headers.get("Range"))
            if rng is not None:
                headers["Range"] = rng
        conn.request(method, "/v1/relay" + target, body=payload, headers=headers)
        resp = conn.getresponse()
        status = int(resp.status)
        content_type = _sanitize_peer_relay_header(resp.getheader("Content-Type")) or "application/octet-stream"
        extra_headers: list[tuple[str, str]] = []
        for passthrough in ("Accept-Ranges", "Content-Range"):
            pval = _sanitize_peer_relay_header(resp.getheader(passthrough))
            if pval is not None:
                extra_headers.append((passthrough, pval))
        head_len: str | None = None
        if method == "HEAD":
            upstream_len = resp.getheader("Content-Length")
            if upstream_len is not None and upstream_len.isascii() and upstream_len.isdigit():
                head_len = upstream_len
            raw = b""
        else:
            raw = resp.read(_PEER_RELAY_MAX_RESPONSE_BYTES + 1)
            if len(raw) > _PEER_RELAY_MAX_RESPONSE_BYTES:
                raise _PeerSnapshotError(502, "peer relay response too large")
        return status, content_type, raw, extra_headers, head_len
    finally:
        conn.close()


def _parse_peer_edge_ts(raw) -> int:
    if isinstance(raw, (int, float)):
        return int(raw)
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return 0
        try:
            return int(float(s))
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return int(dt.timestamp())
        except ValueError:
            return 0
    return 0


def _collect_local_peer_edges(db_path: str, known_labels: set[str], limit: int = 50) -> list[dict]:
    if not db_path or not os.path.isfile(db_path) or not known_labels:
        return []
    label_map = {lbl.lower(): lbl for lbl in known_labels}
    try:
        with contextlib.closing(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            if not {"messages", "message_recipients", "agents"}.issubset(tables):
                return []
            cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(agents)").fetchall()}
            retired_clause = "r.retired_at IS NULL AND " if "retired_at" in cols else ""
            s_prog = "COALESCE(program, '') = 'peer-mail' OR " if "program" in cols else ""
            r_prog = "COALESCE(r.program, '')" if "program" in cols else "''"
            rows = conn.execute(
                f"SELECT m.id, s.name AS sender_name, r.name AS recipient_name,"
                f" COALESCE(m.subject, '') AS subject, m.created_ts"
                f" FROM messages m JOIN agents s ON m.sender_id = s.id"
                f" JOIN message_recipients mr ON mr.message_id = m.id"
                f" JOIN agents r ON mr.agent_id = r.id"
                # Resolve the senders once so messages can use the sender index.
                f" WHERE m.sender_id IN (SELECT id FROM agents WHERE {s_prog}instr(name, '@') > 0)"
                f" AND {retired_clause}{r_prog} != 'peer-mail' AND instr(r.name, '@') = 0"
                " ORDER BY m.created_ts DESC, m.id DESC, mr.agent_id ASC LIMIT ?",
                (max(limit * 2, limit),),
            ).fetchall()
    except sqlite3.Error:
        return []
    edges = []
    for row in rows:
        raw_sender = str(row["sender_name"] or "").strip().lstrip("@")
        if raw_sender.count("@") != 1:
            continue
        from_name, raw_lbl = raw_sender.split("@", 1)
        from_machine = label_map.get(raw_lbl.lower())
        to_name = str(row["recipient_name"] or "").strip()
        if not from_name or not from_machine or not to_name or "@" in to_name:
            continue
        edges.append({
            "id": int(row["id"]), "from_name": from_name, "from_machine": from_machine,
            "to_name": to_name, "subject": str(row["subject"] or ""), "created_ts": _parse_peer_edge_ts(row["created_ts"]),
        })
        if len(edges) >= limit:
            break
    return edges


_PEER_SECRET_KEY_RE = re.compile(
    r"(?:^|_)(?:secret|password|passwd|credential|credentials|api_?key|private_?key|"
    r"bearer|authorization|auth_header|cookie|token|env|environ)(?:_|$)",
    re.IGNORECASE,
)


def _strip_peer_secret_keys(value):
    if isinstance(value, dict):
        return {str(k): _strip_peer_secret_keys(v) for k, v in value.items()
                if isinstance(k, str) and not _PEER_SECRET_KEY_RE.search(k)}
    if isinstance(value, list):
        return [_strip_peer_secret_keys(item) for item in value]
    return value


def _format_peer_snapshot_agent(raw: dict, machine: dict, *, is_local: bool, directory_stale: bool) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    category = str(raw.get("category") or "").strip().lower()
    program = str(raw.get("program") or "").strip()
    if not name or "@" in name or raw.get("retired") or category == "retired" or program == "peer-mail":
        return None
    cleaned = _strip_peer_secret_keys(raw)
    cleaned.pop("parent_party", None)
    conn = machine.get("connection") if isinstance(machine.get("connection"), dict) else {}
    is_stale = (not is_local) and bool(directory_stale)
    raw_running = bool(raw.get("running"))
    running = False if is_stale else raw_running
    act_state = "unknown" if is_stale else (str(raw.get("act_state") or "").strip() or ("wait" if raw_running else "unknown"))
    presence_observed = True if is_local else (False if is_stale else bool(raw.get("presence_observed", False)))
    last_seen_ts = conn.get("last_seen_ts", conn.get("directory_synced_at"))
    offline_since = conn.get("offline_since") if not is_local else None
    raw_id = raw.get("mail_agent_id") if is_local else raw.get("id")
    if raw_id in (None, ""):
        raw_id = raw.get("id")
    aid = str(raw_id) if raw_id not in (None, "") else name
    inst_id = machine["mail_instance_id"]
    annot = cleaned.get("annot")
    role = str(cleaned.get("role") or (annot.get("role") if isinstance(annot, dict) else "") or "").strip()
    entry = {
        **cleaned,
        "party": {"v": 1, "mail_instance_id": inst_id, "agent_id": aid},
        "party_key": f"v1:{inst_id}:{aid}", "mail_instance_id": inst_id, "agent_id": aid,
        "name": name, "qualified_name": f"{name}@{machine['slug']}",
        "machine_id": machine["id"], "machine_name": machine["name"], "machine_slug": machine["slug"],
        "machine_glyph": machine["glyph"], "machine_glyph_id": machine["glyph_id"],
        "machine_emoji": machine.get("emoji"), "machine_color": machine.get("color"),
        "machine_tone_token": machine.get("tone_token"),
        "machine_pattern_id": machine["pattern_id"], "isLocal": is_local, "shareable": True,
        "running": running, "act_state": act_state,
        "presence_observed": presence_observed,
        "program": program, "provider": str(raw.get("provider") or "").strip(),
        "model": str(raw.get("model") or "").strip(), "role": role,
        "peer_id": machine["peer_id"], "directory_stale": bool(directory_stale),
        "stale": is_stale,
        "last_seen_ts": last_seen_ts,
        "offline_since": offline_since,
        "address_confirmation": {"status": "confirmed", "receive_approved": True, "wake_approved": True},
        "allowed_actions": ["mail_open", "mail_send"], "synthetic": False,
    }
    # The peer snapshot is the capability boundary. Our own rows always accept
    # task in /api/agent-role; a remote row must have advertised it in
    # /v1/agents. An older peer omits the key, so a newer cockpit keeps Task
    # off that row.
    if is_local or raw.get("agent_role_task") is True:
        entry["agent_role_task"] = True
    if role and not isinstance(entry.get("annot"), dict):
        entry["annot"] = {"role": role}
    elif role and not entry["annot"].get("role"):
        entry["annot"] = {**entry["annot"], "role": role}
    return entry


def _peer_meta_key(label: str) -> str:
    return f"\0meta:{str(label or '').strip().lower()}"


def _local_meta_key(label: str) -> str:
    return f"\0local:{str(label or '').strip().lower()}"


def _peer_created_at_path() -> str:
    return os.path.join(RUNTIME_DIR, "peer-created-at.json")


def _persisted_peer_created_at(peer: dict) -> int | None:
    """Last learned machine_created_at for this peer, if the pin still matches.

    The in-memory roster is empty right after a dashboard restart, so a peer
    that is offline then would otherwise lose its palette slot. A changed
    base_url or cert_sha256 is a different machine and must not reuse it.
    """
    try:
        with _PEER_CREATED_AT_LOCK:
            with open(_peer_created_at_path(), "r", encoding="utf-8") as handle:
                data = json.load(handle)
    except (OSError, ValueError):
        return None
    peers = data.get("peers") if isinstance(data, dict) else None
    entry = peers.get(str(peer["label"]).strip().lower()) if isinstance(peers, dict) else None
    if not isinstance(entry, dict):
        return None
    if entry.get("base_url") != peer["base_url"]:
        return None
    if entry.get("cert_sha256") != peer["cert_sha256"]:
        return None
    created_at = entry.get("machine_created_at")
    if type(created_at) is not int or created_at < 0:
        return None
    return created_at


def _remember_peer_created_at(peer: dict, created_at: int) -> None:
    """Persist one learned machine_created_at, atomically and only on change."""
    key = str(peer["label"]).strip().lower()
    record = {
        "base_url": peer["base_url"],
        "cert_sha256": peer["cert_sha256"],
        "machine_created_at": created_at,
    }
    try:
        with _PEER_CREATED_AT_LOCK:
            stored: dict = {}
            try:
                with open(_peer_created_at_path(), "r", encoding="utf-8") as handle:
                    loaded = json.load(handle)
                if isinstance(loaded, dict) and isinstance(loaded.get("peers"), dict):
                    stored = dict(loaded["peers"])
            except (OSError, ValueError):
                stored = {}
            if stored.get(key) == record:
                return
            stored[key] = record
            os.makedirs(RUNTIME_DIR, mode=0o700, exist_ok=True)
            _write_private_json(_peer_created_at_path(), {"version": 1, "peers": stored})
    except OSError as exc:
        logging.warning("could not persist peer created_at for %r: %s", peer.get("label"), exc)


def _get_peer_meta(peer: dict) -> dict | None:
    entry = _PEER_LAST_LIVE_ROSTER.get(_peer_meta_key(peer["label"]))
    if entry is not None and not isinstance(entry, dict):
        return None
    if isinstance(entry, dict):
        if entry.get("base_url") not in (None, peer["base_url"]):
            return None
        if entry.get("cert_sha256") not in (None, peer["cert_sha256"]):
            return None
        if entry.get("machine_created_at") is not None:
            return entry
    created_at = _persisted_peer_created_at(peer)
    if created_at is None:
        return entry
    merged = dict(entry) if isinstance(entry, dict) else {}
    merged.setdefault("base_url", peer["base_url"])
    merged.setdefault("cert_sha256", peer["cert_sha256"])
    merged["machine_created_at"] = created_at
    return merged


def _set_peer_meta(peer: dict, *, created_at: int | None = None, auto_style: dict | None = None) -> None:
    key = _peer_meta_key(peer["label"])
    existing = _get_peer_meta(peer)
    entry = dict(existing) if existing is not None else {}
    entry["base_url"] = peer["base_url"]
    entry["cert_sha256"] = peer["cert_sha256"]
    if created_at is not None:
        entry["machine_created_at"] = created_at
    if auto_style is not None:
        entry["auto_style"] = dict(auto_style)
    _PEER_LAST_LIVE_ROSTER[key] = entry
    if created_at is not None and (existing or {}).get("machine_created_at") != created_at:
        _remember_peer_created_at(peer, created_at)


def _validate_remote_local_edges(peer_label: str, raw_local_edges) -> list[dict]:
    if not isinstance(raw_local_edges, list):
        return []
    expected = peer_label.strip().lower()
    validated: list[dict] = []
    for edge in raw_local_edges:
        if not isinstance(edge, dict):
            continue
        raw_from_machine = edge.get("from_machine")
        if raw_from_machine is None or (isinstance(raw_from_machine, str) and not raw_from_machine.strip()):
            from_machine = peer_label
        elif isinstance(raw_from_machine, str) and raw_from_machine.strip().lower() == expected:
            from_machine = peer_label
        else:
            continue
        from_name = str(edge.get("from_name") or "").strip()
        to_name = str(edge.get("to_name") or "").strip()
        if not from_name or not to_name or "@" in from_name or "@" in to_name or from_name.lower() == to_name.lower():
            continue
        validated.append({
            "id": edge.get("id"),
            "from_name": from_name,
            "from_machine": from_machine,
            "to_name": to_name,
            "subject": str(edge.get("subject") or ""),
            "created_ts": _parse_peer_edge_ts(edge.get("created_ts")),
        })
    return validated


def _get_last_live_roster(peer: dict) -> dict | None:
    entry = _PEER_LAST_LIVE_ROSTER.get(peer["label"])
    if not isinstance(entry, dict):
        return None
    if entry.get("base_url") not in (None, peer["base_url"]):
        return None
    if entry.get("cert_sha256") not in (None, peer["cert_sha256"]):
        return None
    if not isinstance(entry.get("agents"), list):
        return None
    return entry


def _snapshot_instance_id(value: object) -> str | None:
    return value if isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", value) else None


def _prune_peer_cache(cache_dict: dict, max_entries: int = _PEER_CACHE_MAX_ENTRIES) -> None:
    while len(cache_dict) > max_entries:
        oldest = next(iter(cache_dict))
        cache_dict.pop(oldest, None)


def _clone_roster_result(res: dict) -> dict:
    cloned = dict(res)
    for key in ("agents", "peer_edges", "local_edges"):
        if isinstance(cloned.get(key), list):
            cloned[key] = list(cloned[key])
    for key in ("raw_style", "machine_style", "stickers"):
        if isinstance(cloned.get(key), dict):
            cloned[key] = dict(cloned[key])
    return cloned


def _build_positive_cached_roster(peer: dict, cached: dict) -> dict:
    cached_style = (
        dict(cached["machine_style"])
        if isinstance(cached.get("machine_style"), dict)
        else _default_machine_style(peer["label"])
    )
    cached_raw_style = dict(cached["raw_style"]) if isinstance(cached.get("raw_style"), dict) else None
    stale = bool(cached.get("directory_stale", False))
    return {
        "state": "connected",
        "conn_label": "Connected",
        "directory_stale": stale,
        "stale": stale,
        "synced_at": cached.get("synced_at"),
        "offline_since": None,
        "auth": "verified",
        "retry_at": None,
        "agents": list(cached["agents"]),
        "peer_edges": list(cached.get("peer_edges") or []),
        "local_edges": list(cached.get("local_edges") or []),
        "raw_style": cached_raw_style,
        "machine_style": cached_style,
        "machine_created_at": cached.get("machine_created_at"),
        "stickers": dict(cached["stickers"]) if isinstance(cached.get("stickers"), dict) else None,
        "mail_instance_id": cached.get("mail_instance_id"),
    }


def _build_failure_roster_result(
    peer: dict,
    failure_entry: dict,
    last_live: dict | None,
    last_meta: dict | None,
) -> dict:
    auth = failure_entry.get("auth") or "unknown"
    retry = failure_entry.get("retry_at")
    offline_since = failure_entry.get("offline_since")
    fallback = failure_entry.get("fallback") if isinstance(failure_entry.get("fallback"), dict) else None
    source = last_live if last_live is not None else fallback
    if source is not None and isinstance(source.get("agents"), list):
        fallback_style = (
            dict(source["machine_style"])
            if isinstance(source.get("machine_style"), dict)
            else _default_machine_style(peer["label"])
        )
        raw_style = dict(source["raw_style"]) if isinstance(source.get("raw_style"), dict) else None
        created_at = source.get("machine_created_at")
        if created_at is None and last_meta is not None:
            created_at = last_meta.get("machine_created_at")
        return {
            "state": "degraded",
            "conn_label": "Degraded",
            "directory_stale": True,
            "stale": True,
            "synced_at": source.get("synced_at"),
            "offline_since": offline_since,
            "auth": "failed" if auth == "failed" else "verified",
            "retry_at": retry,
            "agents": list(source["agents"]),
            "peer_edges": list(source.get("peer_edges") or []) if last_live is None else [],
            "local_edges": list(source.get("local_edges") or []),
            "raw_style": raw_style,
            "machine_style": fallback_style,
            "machine_created_at": created_at,
        }
    meta_created_at = last_meta.get("machine_created_at") if last_meta is not None else None
    return {
        "state": "offline",
        "conn_label": "Offline",
        "directory_stale": False,
        "stale": False,
        "synced_at": None,
        "offline_since": offline_since,
        "auth": auth,
        "retry_at": retry,
        "agents": [],
        "peer_edges": [],
        "local_edges": [],
        "raw_style": None,
        "machine_style": _default_machine_style(peer["label"]),
        "machine_created_at": meta_created_at,
    }


def _build_failure_entry(
    prev: dict | None,
    last_live: dict | None,
    last_meta: dict | None,
    *,
    auth: str,
    fail_epoch: int,
    fail_mono: float,
) -> dict:
    prev_fail = prev if (isinstance(prev, dict) and prev.get("failed")) else None
    fail_count = int(prev_fail.get("fail_count", 0)) + 1 if prev_fail else 1
    cooldown = min(_PEER_FAILURE_COOLDOWN_MAX, _PEER_FAILURE_COOLDOWN_BASE * (2 ** min(fail_count - 1, 4)))
    offline_since = (
        prev_fail["offline_since"]
        if prev_fail is not None and type(prev_fail.get("offline_since")) is int
        else fail_epoch
    )
    retry = fail_epoch + int(math.ceil(cooldown))
    fallback = None
    if last_live is None:
        if isinstance(prev, dict) and not prev.get("failed") and isinstance(prev.get("agents"), list):
            fallback = {
                "synced_at": prev.get("synced_at"),
                "agents": list(prev["agents"]),
                "peer_edges": list(prev.get("peer_edges") or []),
                "local_edges": list(prev.get("local_edges") or []),
                "raw_style": dict(prev["raw_style"]) if isinstance(prev.get("raw_style"), dict) else None,
                "machine_style": dict(prev["machine_style"]) if isinstance(prev.get("machine_style"), dict) else None,
                "machine_created_at": prev.get("machine_created_at"),
            }
        elif prev_fail is not None and isinstance(prev_fail.get("fallback"), dict):
            fallback = prev_fail["fallback"]
    failure_entry = {
        "failed": True,
        "fetched_at": fail_mono,
        "cooldown_until": fail_mono + cooldown,
        "fail_count": fail_count,
        "offline_since": offline_since,
        "retry_at": retry,
        "auth": auth,
        "machine_created_at": (
            fallback.get("machine_created_at") if fallback is not None
            else (last_meta.get("machine_created_at") if last_meta is not None else None)
        ),
    }
    if fallback is not None:
        failure_entry["fallback"] = fallback
    return failure_entry


class _PeerDeadlineUnstarted(Exception):
    """Raised when the request deadline expired before probing the peer."""


def _recent_peer_roster(cached, now, *, timeout=False):
    if not cached or cached.get("failed") or "agents" not in cached:
        return False
    age = now - float(cached.get("fetched_at", -1e9))
    return age < _PEER_SNAPSHOT_TTL or (
        not cached.get("directory_stale") and age < _PEER_TIMEOUT_GRACE
        and (timeout or now < cached.get("retry_after_timeout", 0)))


def _deadline_fallback_roster(cfg: dict, peer: dict, *, timeout=True, epoch_for=None) -> dict:
    cache_key = _peer_cache_key(cfg, peer)
    with _PEER_SNAPSHOT_LOCK:
        now_mono = time.monotonic()
        now_epoch = epoch_for(now_mono) if epoch_for else int(time.time())
        cached = _PEER_SNAPSHOT_CACHE.get(cache_key)
        last_live = _get_last_live_roster(peer)
        last_meta = _get_peer_meta(peer)
        if isinstance(cached, dict):
            if cached.get("failed"):
                if now_mono < float(cached.get("cooldown_until") or 0.0):
                    return _build_failure_roster_result(peer, cached, last_live, last_meta)
            elif _recent_peer_roster(cached, now_mono, timeout=timeout):
                return _build_positive_cached_roster(peer, cached)
        ephemeral_entry = _build_failure_entry(
            cached if isinstance(cached, dict) else None,
            last_live,
            last_meta,
            auth="unknown",
            fail_epoch=now_epoch,
            fail_mono=now_mono,
        )
        return _build_failure_roster_result(peer, ephemeral_entry, last_live, last_meta)


def _fetch_peer_roster(
    cfg: dict,
    peer: dict,
    now_epoch: int | None = None,
    *,
    deadline: float | None = None,
) -> dict:
    start_mono = time.monotonic()

    def _epoch_for(mono_now: float) -> int:
        if now_epoch is None:
            return int(time.time())
        return now_epoch + int(max(0.0, mono_now - start_mono))

    inherited_deadline = getattr(_PEER_SNAPSHOT_DEADLINE, "value", None)
    active_deadline = deadline if deadline is not None else inherited_deadline
    effective_deadline = (
        start_mono + _PEER_SNAPSHOT_TIMEOUT
        if active_deadline is None
        else min(start_mono + _PEER_SNAPSHOT_TIMEOUT, active_deadline)
    )
    cache_key = _peer_cache_key(cfg, peer)
    own_future: Future | None = None
    inflight: Future | None = None
    cached_snapshot: dict | None = None
    with _PEER_SNAPSHOT_LOCK:
        now_mono = time.monotonic()
        cached = _PEER_SNAPSHOT_CACHE.get(cache_key)
        last_live = _get_last_live_roster(peer)
        last_meta = _get_peer_meta(peer)
        if isinstance(cached, dict):
            cached_snapshot = cached
            if cached.get("failed"):
                if now_mono < float(cached.get("cooldown_until") or 0.0):
                    return _build_failure_roster_result(peer, cached, last_live, last_meta)
            elif _recent_peer_roster(cached, now_mono):
                return _build_positive_cached_roster(peer, cached)
        inflight = _PEER_SNAPSHOT_INFLIGHT.get(cache_key)
        if inflight is None:
            own_future = Future()
            _PEER_SNAPSHOT_INFLIGHT[cache_key] = own_future

    if inflight is not None:
        try:
            wait_limit = max(0.0, effective_deadline - time.monotonic())
            shared = inflight.result(timeout=wait_limit)
            return _clone_roster_result(shared)
        except Exception as exc:
            return _deadline_fallback_roster(cfg, peer, timeout=isinstance(exc, TimeoutError), epoch_for=_epoch_for)

    result_to_publish: dict | None = None
    try:
        if active_deadline is None:
            req_timeout = _PEER_SNAPSHOT_TIMEOUT
        else:
            rem = effective_deadline - time.monotonic()
            if rem <= 0:
                raise _PeerDeadlineUnstarted()
            req_timeout = min(_PEER_SNAPSHOT_TIMEOUT, rem)
        resp = _mtls_get_peer_agents(cfg, peer, req_timeout)
        raw_agents = resp.get("agents") if isinstance(resp, dict) else None
        if not isinstance(raw_agents, list):
            raise ValueError("invalid peer roster payload")
        stats = resp.get("stickers")
        if not isinstance(stats, dict) or not all(type(stats.get(k)) is int and 0 <= stats[k] < 2**53
                                                  for k in ("revision", "count")):
            stats = None
        else:
            identity = stats.get("origin_instance")
            stats = {"revision": stats["revision"], "count": stats["count"]}
            if isinstance(identity, str) and re.fullmatch("[0-9a-f]{32}", identity):
                stats["origin_instance"] = identity
        raw_edges = resp.get("peer_edges") if isinstance(resp.get("peer_edges"), list) else []
        validated_local_edges = _validate_remote_local_edges(peer["label"], resp.get("local_edges"))
        raw_style_in = resp.get("machine_style")
        raw_style = dict(raw_style_in) if isinstance(raw_style_in, dict) else None
        advertised_style = (
            _resolve_machine_style(peer["label"], raw_style)
            if raw_style is not None
            else None
        )
        advertised_created_at = _parse_peer_created_at(resp.get("machine_created_at"))
        roster_observed = resp.get("roster_observed")
        roster_stale = bool(resp.get("roster_stale", False))
        unobserved_or_stale_empty = (roster_observed is False) or (roster_stale and not raw_agents)
        if unobserved_or_stale_empty:
            with _PEER_SNAPSHOT_LOCK:
                last_live = _get_last_live_roster(peer)
                last_meta = _get_peer_meta(peer)
            if last_live is not None:
                retained_agents = list(last_live["agents"])
                synced_at = last_live.get("synced_at")
            else:
                retained_agents = []
                synced_at = None
            retained_local_edges = (
                list(validated_local_edges)
                if validated_local_edges
                else (list(last_live.get("local_edges") or []) if last_live is not None else [])
            )
            if raw_style is not None:
                effective_raw_style = raw_style
            elif last_live is not None and isinstance(last_live.get("raw_style"), dict):
                effective_raw_style = dict(last_live["raw_style"])
            else:
                effective_raw_style = None
            if advertised_style is not None:
                effective_style = advertised_style
            elif last_live is not None and isinstance(last_live.get("machine_style"), dict):
                effective_style = dict(last_live["machine_style"])
            else:
                effective_style = _default_machine_style(peer["label"])
            if advertised_created_at is not None:
                effective_created_at = advertised_created_at
            elif last_meta is not None and last_meta.get("machine_created_at") is not None:
                effective_created_at = last_meta.get("machine_created_at")
            elif last_live is not None:
                effective_created_at = last_live.get("machine_created_at")
            else:
                effective_created_at = None
            with _PEER_SNAPSHOT_LOCK:
                if effective_created_at is not None:
                    _set_peer_meta(peer, created_at=effective_created_at)
                _PEER_SNAPSHOT_CACHE[cache_key] = {
                    "fetched_at": time.monotonic(), "synced_at": synced_at, "directory_stale": True,
                    "agents": list(retained_agents), "peer_edges": list(raw_edges),
                    "local_edges": list(retained_local_edges),
                    "raw_style": dict(effective_raw_style) if effective_raw_style is not None else None,
                    "machine_style": dict(effective_style),
                    "machine_created_at": effective_created_at,
                }
                _prune_peer_cache(_PEER_SNAPSHOT_CACHE)
                _prune_peer_cache(_PEER_LAST_LIVE_ROSTER)
            result_to_publish = {
                "state": "connected",
                "conn_label": "Connected",
                "directory_stale": True,
                "stale": True,
                "synced_at": synced_at,
                "offline_since": None,
                "auth": "verified",
                "retry_at": None,
                "agents": list(retained_agents),
                "peer_edges": list(raw_edges),
                "local_edges": list(retained_local_edges),
                "raw_style": dict(effective_raw_style) if effective_raw_style is not None else None,
                "machine_style": dict(effective_style),
                "machine_created_at": effective_created_at,
            }
            return result_to_publish
        # Only the pinned peer's fresh, correctly labelled roster can attest identity.
        instance_id = None
        if (resp.get("machine_label") == peer["label"] and roster_observed is True
                and resp.get("roster_stale") is False):
            instance_id = _snapshot_instance_id(resp.get("mail_instance_id"))
        synced_at = int(time.time())
        directory_stale = roster_stale
        effective_style = (
            advertised_style if advertised_style is not None else _default_machine_style(peer["label"])
        )
        with _PEER_SNAPSHOT_LOCK:
            _PEER_LAST_LIVE_ROSTER[peer["label"]] = {
                "base_url": peer["base_url"], "cert_sha256": peer["cert_sha256"],
                "synced_at": synced_at, "agents": list(raw_agents),
                "local_edges": list(validated_local_edges),
                "raw_style": dict(raw_style) if raw_style is not None else None,
                "machine_style": dict(effective_style),
                "machine_created_at": advertised_created_at,
            }
            if advertised_created_at is not None:
                _set_peer_meta(peer, created_at=advertised_created_at)
            _PEER_SNAPSHOT_CACHE[cache_key] = {
                "fetched_at": time.monotonic(), "synced_at": synced_at, "directory_stale": directory_stale,
                "mail_instance_id": instance_id,
                "agents": list(raw_agents), "peer_edges": list(raw_edges),
                "local_edges": list(validated_local_edges),
                "raw_style": dict(raw_style) if raw_style is not None else None,
                "machine_style": dict(effective_style),
                "machine_created_at": advertised_created_at, "stickers": stats,
            }
            _prune_peer_cache(_PEER_SNAPSHOT_CACHE)
            _prune_peer_cache(_PEER_LAST_LIVE_ROSTER)
        result_to_publish = {
            "state": "connected",
            "conn_label": "Connected",
            "directory_stale": directory_stale,
            "stale": directory_stale,
            "synced_at": synced_at,
            "offline_since": None,
            "auth": "verified",
            "retry_at": None,
            "mail_instance_id": instance_id,
            "agents": list(raw_agents),
            "peer_edges": list(raw_edges),
            "local_edges": list(validated_local_edges),
            "raw_style": dict(raw_style) if raw_style is not None else None,
            "machine_style": dict(effective_style),
            "machine_created_at": advertised_created_at, "stickers": stats,
        }
        return result_to_publish
    except _PeerDeadlineUnstarted:
        result_to_publish = _deadline_fallback_roster(cfg, peer, epoch_for=_epoch_for)
        return result_to_publish
    except Exception as exc:
        auth = "failed" if (getattr(exc, "status", None) == 403 or isinstance(exc, ssl.SSLError)) else "unknown"
        with _PEER_SNAPSHOT_LOCK:
            fail_mono = time.monotonic()
            fail_epoch = _epoch_for(fail_mono)
            last_live = _get_last_live_roster(peer)
            last_meta = _get_peer_meta(peer)
            current_cached = _PEER_SNAPSHOT_CACHE.get(cache_key)
            if isinstance(exc, TimeoutError) and _recent_peer_roster(current_cached, fail_mono, timeout=True):
                # Retry after one poll interval. Never move the last successful observation.
                current_cached["retry_after_timeout"] = fail_mono + _PEER_SNAPSHOT_TTL
                result_to_publish = _build_positive_cached_roster(peer, current_cached)
                return result_to_publish
            prev = current_cached if isinstance(current_cached, dict) else cached_snapshot
            failure_entry = _build_failure_entry(
                prev if isinstance(prev, dict) else None,
                last_live,
                last_meta,
                auth=auth,
                fail_epoch=fail_epoch,
                fail_mono=fail_mono,
            )
            _PEER_SNAPSHOT_CACHE[cache_key] = failure_entry
            _prune_peer_cache(_PEER_SNAPSHOT_CACHE)
        result_to_publish = _build_failure_roster_result(peer, failure_entry, last_live, last_meta)
        return result_to_publish
    finally:
        if own_future is not None:
            with _PEER_SNAPSHOT_LOCK:
                if _PEER_SNAPSHOT_INFLIGHT.get(cache_key) is own_future:
                    _PEER_SNAPSHOT_INFLIGHT.pop(cache_key, None)
            if not own_future.done():
                if result_to_publish is not None:
                    own_future.set_result(_clone_roster_result(result_to_publish))
                else:
                    fail_mono = time.monotonic()
                    fail_epoch = _epoch_for(fail_mono)
                    own_future.set_result(_build_failure_roster_result(
                        peer,
                        {"auth": "unknown", "retry_at": fail_epoch + int(math.ceil(_PEER_FAILURE_COOLDOWN_BASE)),
                         "offline_since": fail_epoch},
                        None,
                        None,
                    ))


def _peer_snapshot_party_ref(agent: dict) -> dict:
    return {
        "party": agent["party"], "party_key": agent["party_key"],
        "name": agent["name"], "machine_id": agent["machine_id"], "isLocal": agent["isLocal"],
    }


def _resolve_local_peer_style_state(cfg: dict) -> tuple[dict, dict]:
    self_label = cfg["self_label"]
    peers = cfg["peers"]
    created_at_by_label: dict[str, int | None] = {self_label: cfg.get("created_at")}
    with _PEER_SNAPSHOT_LOCK:
        for lbl, peer in peers.items():
            cache_key = _peer_cache_key(cfg, peer)
            cached = _PEER_SNAPSHOT_CACHE.get(cache_key)
            peer_ts = cached.get("machine_created_at") if isinstance(cached, dict) else None
            if peer_ts is None:
                meta = _get_peer_meta(peer)
                if meta is not None:
                    peer_ts = meta.get("machine_created_at")
            if peer_ts is None:
                last_live = _get_last_live_roster(peer)
                if last_live is not None:
                    peer_ts = last_live.get("machine_created_at")
            created_at_by_label[lbl] = peer_ts
        order_indices = _compute_machine_order_indices(created_at_by_label)
        if order_indices:
            auto_style = _default_machine_style(self_label, order_index=order_indices[self_label])
            _PEER_LAST_LIVE_ROSTER[_local_meta_key(self_label)] = {
                "config_path": cfg["config_path"],
                "auto_style": dict(auto_style),
            }
            _prune_peer_cache(_PEER_LAST_LIVE_ROSTER)
        else:
            local_meta = _PEER_LAST_LIVE_ROSTER.get(_local_meta_key(self_label))
            if (
                isinstance(local_meta, dict)
                and local_meta.get("config_path") == cfg["config_path"]
                and isinstance(local_meta.get("auto_style"), dict)
            ):
                auto_style = dict(local_meta["auto_style"])
            else:
                auto_style = _default_machine_style(self_label)
    resolved = _resolve_machine_style(self_label, cfg.get("raw_machine_style"), auto_style=auto_style)
    return resolved, auto_style


def _peer_snapshot_payload() -> dict:
    cfg = _load_peer_snapshot_config()
    if cfg is None:
        return {"configured": False, "version": 1, "synthetic": False, "machines": [], "agents": [], "messages": []}

    now = int(time.time())
    overall_deadline = time.monotonic() + _PEER_SNAPSHOT_OVERALL_TIMEOUT
    self_label = cfg["self_label"]
    peers = cfg["peers"]
    peer_labels = sorted(peers.keys())
    results: dict[str, dict] = {}
    def _run_peer_fetch(peer_cfg: dict, deadline_ts: float) -> dict:
        prev = getattr(_PEER_SNAPSHOT_DEADLINE, "value", None)
        _PEER_SNAPSHOT_DEADLINE.value = deadline_ts
        try:
            return _fetch_peer_roster(cfg, peer_cfg, None)
        finally:
            _PEER_SNAPSHOT_DEADLINE.value = prev

    if peer_labels:
        pool = ThreadPoolExecutor(max_workers=min(len(peer_labels), 16))
        try:
            futs = {
                pool.submit(_run_peer_fetch, peers[lbl], overall_deadline): lbl
                for lbl in peer_labels
            }
            rem = max(0.0, overall_deadline - time.monotonic())
            done, not_done = wait(futs.keys(), timeout=rem)
            for fut in done:
                lbl = futs[fut]
                try:
                    results[lbl] = fut.result()
                except Exception:
                    results[lbl] = _deadline_fallback_roster(cfg, peers[lbl], timeout=False)
            for fut in not_done:
                lbl = futs[fut]
                fut.cancel()
                results[lbl] = _deadline_fallback_roster(cfg, peers[lbl])
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    created_at_by_label: dict[str, int | None] = {self_label: cfg.get("created_at")}
    for lbl in peer_labels:
        created_at_by_label[lbl] = results[lbl].get("machine_created_at")
    order_indices = _compute_machine_order_indices(created_at_by_label)
    peer_styles: dict[str, dict] = {}
    with _PEER_SNAPSHOT_LOCK:
        if order_indices:
            local_auto = _default_machine_style(self_label, order_index=order_indices[self_label])
            _PEER_LAST_LIVE_ROSTER[_local_meta_key(self_label)] = {
                "config_path": cfg["config_path"],
                "auto_style": dict(local_auto),
            }
            local_style = _resolve_machine_style(self_label, cfg.get("raw_machine_style"), auto_style=local_auto)
            for lbl in peer_labels:
                peer_auto = _default_machine_style(lbl, order_index=order_indices[lbl])
                _set_peer_meta(peers[lbl], created_at=created_at_by_label[lbl], auto_style=peer_auto)
                peer_styles[lbl] = _resolve_machine_style(lbl, results[lbl].get("raw_style"), auto_style=peer_auto)
            _prune_peer_cache(_PEER_LAST_LIVE_ROSTER)
        else:
            local_meta = _PEER_LAST_LIVE_ROSTER.get(_local_meta_key(self_label))
            if (
                isinstance(local_meta, dict)
                and local_meta.get("config_path") == cfg["config_path"]
                and isinstance(local_meta.get("auto_style"), dict)
            ):
                local_auto = dict(local_meta["auto_style"])
            else:
                local_auto = _default_machine_style(self_label)
            local_style = _resolve_machine_style(self_label, cfg.get("raw_machine_style"), auto_style=local_auto)
            for lbl in peer_labels:
                pmeta = _get_peer_meta(peers[lbl])
                if isinstance(pmeta, dict) and isinstance(pmeta.get("auto_style"), dict):
                    peer_styles[lbl] = _resolve_machine_style(
                        lbl,
                        results[lbl].get("raw_style"),
                        auto_style=pmeta["auto_style"],
                    )
                else:
                    peer_styles[lbl] = dict(results[lbl]["machine_style"])

    # Local, display-only overrides. They never enter what this machine
    # advertises to peers; the shared style stays untouched.
    peer_color_overrides = cfg.get("peer_colors") or {}
    for lbl in peer_labels:
        override = peer_color_overrides.get(lbl)
        if override:
            peer_styles[lbl] = {**peer_styles[lbl], "color": override}

    local_inst = f"peer-{self_label}"
    local_machine = {
        "id": local_inst, "mail_instance_id": local_inst, "peer_id": self_label,
        "name": self_label, "slug": self_label.lower(),
        "glyph": local_style["glyph"], "glyph_id": local_style["glyph_id"],
        "emoji": local_style["emoji"], "color": local_style["color"],
        "pattern_id": local_style["pattern_id"], "tone_token": local_style["tone_token"],
        "custom_style": bool(local_style.get("custom", False)),
        "isLocal": True, "shareable": True,
        "connection": {"state": "connected", "label": "Connected", "last_contact_at": now,
                       "last_seen_ts": now, "offline_since": None,
                       "next_retry_at": None, "auth_state": "verified", "directory_synced_at": now, "directory_stale": False, "stale": False},
    }
    machines, agents, raw_edges_by_target = [local_machine], [], []
    try:
        scope = _roster_scope()
        local_machine["mail_instance_id"] = _snapshot_instance_id(scope.get("mail_instance_id")) or local_inst
        parsed_local = json.loads(_roster_response_body(_AGENTS_REUSE, HISTORY_DAYS_DEFAULT, "live").decode("utf-8"))
        local_rows = parsed_local.get("agents") if isinstance(parsed_local, dict) else []
    except Exception:
        local_rows = []
    seen_local: set[str] = set()
    for row in local_rows or []:
        formatted = _format_peer_snapshot_agent(row, local_machine, is_local=True, directory_stale=False)
        if formatted is not None and formatted["name"].lower() not in seen_local:
            seen_local.add(formatted["name"].lower())
            agents.append(formatted)

    local_db = DB_PATH or _resolve_mail_db()
    if local_db and peers:
        for edge in _collect_local_peer_edges(local_db, set(peers.keys()), limit=50):
            raw_edges_by_target.append((self_label, edge))

    # Keep ambiguous identities out of party keys and direct reply routes.
    identities = Counter(_snapshot_instance_id(r.get("mail_instance_id")) for r in results.values())
    identities[local_machine["mail_instance_id"]] += 1
    for lbl in peer_labels:
        res = results[lbl]
        state = res["state"]
        conn_label = res["conn_label"]
        stale = res["directory_stale"]
        synced_at = res["synced_at"]
        auth = res["auth"]
        retry_at = res["retry_at"]
        raw_remote = res["agents"]
        remote_edges = res["peer_edges"]
        remote_local_edges = res["local_edges"]
        peer_style = peer_styles[lbl]
        peer_inst = f"peer-{lbl}"
        instance_id = _snapshot_instance_id(res.get("mail_instance_id"))
        if stale or auth != "verified" or state != "connected" or identities[instance_id] != 1:
            instance_id = None
        peer_machine = {
            "id": peer_inst, "mail_instance_id": instance_id or peer_inst,
            "peer_id": lbl, "name": lbl, "slug": lbl.lower(),
            "glyph": peer_style["glyph"], "glyph_id": peer_style["glyph_id"],
            "emoji": peer_style["emoji"], "color": peer_style["color"],
            "pattern_id": peer_style["pattern_id"], "tone_token": peer_style["tone_token"],
            "custom_style": bool(peer_style.get("custom", False)),
            "isLocal": False, "shareable": True,
            "connection": {"state": state, "label": conn_label, "last_contact_at": synced_at,
                           "last_seen_ts": synced_at, "offline_since": res.get("offline_since"),
                           "next_retry_at": retry_at, "auth_state": auth, "directory_synced_at": synced_at,
                           "directory_stale": stale, "stale": bool(res.get("stale", stale))},
        }
        if peer_color_overrides.get(lbl):
            peer_machine["color_override"] = True
        if res.get("stickers"):
            peer_machine["stickers"] = res["stickers"]
        machines.append(peer_machine)
        seen_remote: set[str] = set()
        for row in raw_remote:
            formatted = _format_peer_snapshot_agent(row, peer_machine, is_local=False, directory_stale=stale)
            if formatted is not None and formatted["name"].lower() not in seen_remote:
                seen_remote.add(formatted["name"].lower())
                agents.append(formatted)
        for edge in remote_edges:
            raw_edges_by_target.append((lbl, edge))
        for edge in remote_local_edges:
            raw_edges_by_target.append((lbl, edge))

    agent_map = {(a["peer_id"].lower(), a["name"].lower()): a for a in agents}
    machine_ids = {machine["peer_id"].lower(): machine["id"] for machine in machines}
    for agent in agents:
        parent = agent_card.parent_name(agent.get("parent_agent"), agent["name"])
        if parent:
            parent_name, parent_label = agent_card.peer_parent_address(parent) or (parent, agent["peer_id"])
            parent_row = agent_map.get((parent_label.lower(), parent_name.lower()))
            agent["parent_party"] = {
                "name": parent_row["name"] if parent_row else parent_name,
                "machine_id": machine_ids.get(parent_label.lower(), f"peer-{parent_label}"),
            }
    messages, seen_edges, seen_ids, seen_msg_ids = [], set(), set(), set()
    for to_machine, edge in raw_edges_by_target:
        if not isinstance(edge, dict):
            continue
        sender = agent_map.get((str(edge.get("from_machine") or "").strip().lower(), str(edge.get("from_name") or "").strip().lower()))
        recipient = agent_map.get((to_machine.lower(), str(edge.get("to_name") or "").strip().lower()))
        if sender is None or recipient is None or sender["party_key"] == recipient["party_key"]:
            continue
        edge_id = edge.get("id")
        subject = str(edge.get("subject") or "")
        try:
            created_ts = int(edge.get("created_ts") or 0)
        except (TypeError, ValueError):
            created_ts = 0
        dedup_content = (sender["party_key"], recipient["party_key"], subject, created_ts)
        dedup_src = (
            (to_machine.lower(), edge_id, sender["party_key"], recipient["party_key"])
            if edge_id is not None
            else None
        )
        if dedup_content in seen_edges or (dedup_src is not None and dedup_src in seen_ids):
            continue
        seen_edges.add(dedup_content)
        if dedup_src is not None:
            seen_ids.add(dedup_src)
        msg_id = f"peer-edge-{to_machine}-{edge_id}-{recipient['name']}"
        if msg_id in seen_msg_ids:
            msg_id = f"peer-edge-{to_machine}-{edge_id}-{sender['name']}-{recipient['name']}-{len(messages)}"
        seen_msg_ids.add(msg_id)
        messages.append({
            "id": msg_id,
            "delivery_state": "delivered", "resolution_state": "resolved",
            "shareable": True, "synthetic": False,
            "subject": subject, "created_ts": created_ts, "delivered_at": created_ts,
            "sender_party": _peer_snapshot_party_ref(sender),
            "recipients": [_peer_snapshot_party_ref(recipient)],
        })
    messages.sort(key=lambda m: (-m["created_ts"], m["id"]))
    return {"configured": True, "version": 1, "synthetic": False, "machines": machines, "agents": agents, "messages": messages}


def _write_peer_config_file(cfg_path: Path, data: dict) -> bool:
    raw_out = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(cfg_path.parent), prefix=".peer-mail.", suffix=".tmp")
        try:
            try:
                os.fchmod(fd, 0o600)
            except AttributeError:
                os.chmod(tmp_name, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(raw_out)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_name, cfg_path)
        except Exception:
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)
            raise
    except OSError:
        return False
    return True


def _update_peer_color_override(payload: dict) -> tuple[int, dict]:
    """Save or clear this machine's display-only color for one configured peer."""
    if "emoji" in payload:
        return 400, {"ok": False, "error": "peer overrides support color only"}
    if "color" not in payload:
        return 400, {"ok": False, "error": "color is required for a peer override"}
    color, color_err = _validate_machine_style_color(payload.get("color"))
    if color_err is not None:
        return 400, {"ok": False, "error": color_err}
    with _PEER_STYLE_WRITE_LOCK:
        cfg = _load_peer_snapshot_config()
        if cfg is None:
            return 404, {"ok": False, "error": "peer_mail_unconfigured"}
        label = str(payload.get("peer") or "").strip()
        if label not in cfg["peers"]:
            return 400, {"ok": False, "error": "unknown_peer"}
        cfg_path = Path(cfg["config_path"])
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return 500, {"ok": False, "error": "peer_config_read_failed"}
        if not isinstance(data, dict):
            return 500, {"ok": False, "error": "peer_config_invalid"}
        colors = _parse_peer_colors(data.get("peer_colors"), set(cfg["peers"]))
        if color is None:
            colors.pop(label, None)
        else:
            colors[label] = color
        if colors:
            data["peer_colors"] = colors
        else:
            data.pop("peer_colors", None)
        if cfg["created_at"] is not None and _parse_peer_created_at(data.get("created_at")) is None:
            data["created_at"] = cfg["created_at"]
        if not _write_peer_config_file(cfg_path, data):
            return 500, {"ok": False, "error": "peer_config_write_failed"}
        return 200, {"ok": True, "peer": label, "color": color, "peer_colors": dict(colors)}


def _update_peer_machine_style(payload: dict) -> tuple[int, dict]:
    if "peer" in payload:
        return _update_peer_color_override(payload)
    has_emoji = "emoji" in payload
    has_color = "color" in payload
    next_emoji = None
    next_color = None
    if has_emoji:
        next_emoji, emoji_err = _validate_machine_style_emoji(payload.get("emoji"))
        if emoji_err is not None:
            return 400, {"ok": False, "error": emoji_err}
    if has_color:
        next_color, color_err = _validate_machine_style_color(payload.get("color"))
        if color_err is not None:
            return 400, {"ok": False, "error": color_err}
    with _PEER_STYLE_WRITE_LOCK:
        cfg = _load_peer_snapshot_config()
        if cfg is None:
            return 404, {"ok": False, "error": "peer_mail_unconfigured"}
        cfg_path = Path(cfg["config_path"])
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return 500, {"ok": False, "error": "peer_config_read_failed"}
        if not isinstance(data, dict):
            return 500, {"ok": False, "error": "peer_config_invalid"}
        existing = data.get("machine_style") if isinstance(data.get("machine_style"), dict) else {}
        if has_emoji:
            final_emoji = next_emoji
        else:
            parsed_existing_emoji, err = _validate_machine_style_emoji(existing.get("emoji"))
            final_emoji = parsed_existing_emoji if err is None else None
        if has_color:
            final_color = next_color
        else:
            parsed_existing_color, err = _validate_machine_style_color(existing.get("color"))
            final_color = parsed_existing_color if err is None else None
        style_obj: dict[str, str] = {}
        if final_emoji is not None:
            style_obj["emoji"] = final_emoji
        if final_color is not None:
            style_obj["color"] = final_color
        if style_obj:
            data["machine_style"] = style_obj
        else:
            data.pop("machine_style", None)
        if not _write_peer_config_file(cfg_path, data):
            return 500, {"ok": False, "error": "peer_config_write_failed"}
        with _PEER_SNAPSHOT_LOCK:
            _PEER_SNAPSHOT_CACHE.clear()
        updated_cfg = {**cfg, "raw_machine_style": dict(style_obj) if style_obj else None}
        resolved, auto = _resolve_local_peer_style_state(updated_cfg)
        return 200, {"ok": True, "style": resolved, "auto_style": auto}


def _peer_spawn_catalog():
    # The dashboard's compact picker also permits bare model and folder names.
    source = spawn_names_payload()
    for provider in source.get("providers", []):
        provider["models"] = [
            {"id": m, "default": m == provider.get("default_model")} if isinstance(m, str) else m
            for m in provider.get("models", [])]
    source["dirs"] = [{"path": d} if isinstance(d, str) else d for d in source.get("dirs", [])]
    return source


_peer_spawns = {}
_peer_spawn_lock = threading.Lock()


def _peer_spawn(raw, body):
    # Only Peer Mail can issue this one-use ticket after mutual TLS. The
    # authenticated machine scopes catalog IDs, receipts and remembered folders.
    try:
        (Path.home() / (".orrery-peer-spawn-" + hashlib.sha256(raw).hexdigest())).unlink()
    except OSError:
        return 403, {"error": "request_denied"}
    try:
        from dashboard import mobile_relay as relay
    except ModuleNotFoundError:
        import mobile_relay as relay
    peer, method = body["peer"], body["method"]
    parts = urlparse(body["target"])
    with _peer_spawn_lock:
        if peer not in _peer_spawns:
            _peer_spawns[peer] = relay.mobile_spawn.MobileSpawn(
                _peer_spawn_catalog, lambda opts: do_spawn_held(dict(opts, require_spawn_root=True)),
                spawn_launch_status, directories=lambda path, mode: spawn_directory_suggestions(path or "", mode=mode),
                search=spawn_directory_search)
        spawn = _peer_spawns[peer]
    try:
        if method == "POST":
            payload = relay.mobile_input.decode_json(body["payload"].encode(), max_bytes=(
                relay.MAX_CHILD_HANDOFF_BYTES if body["child"] else relay.mobile_input.MAX_JSON_BYTES))
            parent = parent_id = None
            if body["child"]:
                sender = payload.get("sender")
                if (not isinstance(sender, dict) or not isinstance(sender.get("name"), str)
                        or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,127}", sender["name"])
                        or not isinstance(payload.get("launch"), dict)):
                    return 400, {"error": "invalid_launch"}
                parent, parent_id = f"{sender['name']}@{peer}", sender.get("id")
                payload = payload["launch"]
            return 200, spawn.launch(peer, payload, parent=parent, parent_id=parent_id)
        if parts.path in relay.SPAWN_FOLDER_ROUTES:
            token, index, query = relay.Handler._spawn_folder_query(parts)
            return 200, spawn.folders(peer, token, index, query=query, validate_only=method == "HEAD")
        if parts.path == "/view/spawn/status":
            query = parse_qs(parts.query, keep_blank_values=True)
            if set(query) == {"receipt"} and len(query["receipt"]) == 1:
                return 200, spawn.status(peer, query["receipt"][0])
        if parts.path == "/view/spawn" and not parts.query:
            return 200, {} if method == "HEAD" else spawn.catalog(peer, configurable=True)
        return 400, {"error": "invalid_launch"}
    except relay.mobile_spawn.SpawnError as exc:
        reason = exc.reason or {
            "folder_unavailable": "Choose a folder under the destination's allowed launch roots.",
            "catalog_expired": "Refresh launch options on the destination.",
            "invalid_launch": "Choose a model, harness and folder from the destination's current catalog.",
        }.get(str(exc))
        return exc.status, {"error": str(exc), **({"reason": reason} if reason else {})}
    except relay.mobile_input.InputUnavailable:
        return 400, {"error": "invalid_launch"}
    except (OSError, ValueError):
        return 503, {"error": "launch_unavailable"}


class Handler(BaseHTTPRequestHandler):
    def _handle_peer_style(self, method: str):
        if not _is_loopback_client(self.client_address[0]):
            self._send(403, b'{"ok":false,"error":"loopback_only"}', "application/json; charset=utf-8")
            return
        if method == "GET":
            cfg = _load_peer_snapshot_config()
            if cfg is None:
                payload = {"configured": False, "machine": None, "style": None, "auto_style": None, "peer_colors": {}}
            else:
                self_label = cfg["self_label"]
                style, auto_style = _resolve_local_peer_style_state(cfg)
                payload = {
                    "configured": True,
                    "machine": self_label,
                    "style": style,
                    "auto_style": auto_style,
                    "peer_colors": dict(cfg.get("peer_colors") or {}),
                }
            self._send(
                200,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                "application/json; charset=utf-8",
            )
            return
        content_type = self.headers.get_content_type().lower()
        if content_type != "application/json":
            self._send(
                415,
                json.dumps({"ok": False, "error": "Content-Type must be application/json"}).encode("utf-8"),
                "application/json; charset=utf-8",
            )
            return
        origin = (self.headers.get("Origin") or "").strip()
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if origin or fetch_site:
            if ((origin and not legacy_http_admission.origin_matches(origin, self._legacy_origins))
                    or (fetch_site and fetch_site != "same-origin")):
                self.close_connection = True
                self._send(
                    403,
                    json.dumps({"ok": False, "error": "cross-origin POST rejected"}).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
                return
        if self.headers.get("Transfer-Encoding"):
            self._send(400, b'{"ok":false,"error":"invalid_request"}', "application/json; charset=utf-8")
            return
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            self._send(400, b'{"ok":false,"error":"invalid_content_length"}', "application/json; charset=utf-8")
            return
        content_length = int(lengths[0])
        if content_length > _PEER_STYLE_MAX_BODY_BYTES:
            self.close_connection = True
            self._send(413, b'{"ok":false,"error":"payload_too_large"}', "application/json; charset=utf-8")
            return
        body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
        if len(body_bytes) != content_length:
            self._send(400, b'{"ok":false,"error":"truncated_request_body"}', "application/json; charset=utf-8")
            return
        try:
            body = json.loads(body_bytes.decode("utf-8"))
        except Exception:
            self._send(400, b'{"ok":false,"error":"invalid_json"}', "application/json; charset=utf-8")
            return
        if not isinstance(body, dict):
            self._send(400, b'{"ok":false,"error":"JSON body must be an object"}', "application/json; charset=utf-8")
            return
        status, result = _update_peer_machine_style(body)
        self._send(
            status,
            json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _voice_upgrade(self):
        self.close_connection = True
        rest = self.path[len(_PEER_RELAY_PREFIX):]
        label, _, tail = rest.partition("/")
        if (self.command != "GET" or not _PEER_LABEL_RE.fullmatch(label) or ".." in label
                or tail not in ("voice/ws", "voice/status")):
            return 404
        if (not _is_loopback_client(self.client_address[0]) or "Origin" in self.headers
                or self.headers.get("X-Orrery-Voice") != "1"):
            return 403
        cfg = _load_peer_snapshot_config()
        peer = cfg and cfg["peers"].get(label)
        if not peer:
            return 403
        try:
            # The installer copies the Mail package's stdlib module next to server.py.
            try:
                import voice_relay
            except ModuleNotFoundError:
                from agentstack_mail import voice_relay
            return voice_relay.forward(self, "/" + tail, lambda: _connect_relay(cfg, peer, 6))
        except (OSError, ValueError, _PeerSnapshotError, ImportError):
            return 503

    def _handle_peer_relay(self, method: str):
        if self.headers.get("Upgrade"):
            status = self._voice_upgrade()
            if status:
                self._send(status, b'{"error":"voice_unavailable"}', "application/json")
            return
        parsed = _parse_peer_relay_request(method, self.path)
        if parsed is None:
            self._send(404, b'{"ok":false,"error":"not_found"}', "application/json; charset=utf-8")
            return
        peer_label, relay_path, target = parsed
        if relay_path.startswith("/view/stickers"):
            try:
                from dashboard import mobile_stickers
            except ModuleNotFoundError:
                import mobile_stickers
            if not mobile_stickers.trusted(self, write=method == "POST"):
                self.close_connection = True
                self._send(403, b'{"error":"request_denied"}', "application/json")
                return
        machine_request = relay_path in _PEER_MACHINE_RESOURCE_PATHS
        if (machine_request or relay_path == "/api/agent-role") and not _is_loopback_client(self.client_address[0]):
            self.close_connection = True
            self._send(403, b'{"ok":false,"error":"loopback_only"}', "application/json; charset=utf-8")
            return
        cfg = _load_peer_snapshot_config()
        if cfg is None:
            self._send(404, b'{"ok":false,"error":"peer_mail_unconfigured"}', "application/json; charset=utf-8")
            return
        peer = next((p for lbl, p in cfg["peers"].items() if lbl.lower() == peer_label.lower()), None)
        if peer is None:
            self._send(404, b'{"ok":false,"error":"unknown_peer"}', "application/json; charset=utf-8")
            return

        body_bytes: bytes | None = None
        if method == "POST":
            content_type = self.headers.get_content_type().lower()
            if content_type != "application/json":
                self._send(
                    415,
                    json.dumps({"ok": False, "error": "Content-Type must be application/json"}).encode("utf-8"),
                    "application/json; charset=utf-8",
                )
                return
            origin = (self.headers.get("Origin") or "").strip()
            fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            if origin or fetch_site:
                if ((origin and not legacy_http_admission.origin_matches(origin, self._legacy_origins))
                        or (fetch_site and fetch_site != "same-origin")):
                    self.close_connection = True
                    self._send(
                        403,
                        json.dumps({"ok": False, "error": "cross-origin POST rejected"}).encode("utf-8"),
                        "application/json; charset=utf-8",
                    )
                    return
            if self.headers.get("Transfer-Encoding"):
                self._send(400, b'{"ok":false,"error":"invalid_request"}', "application/json; charset=utf-8")
                return
            lengths = self.headers.get_all("Content-Length", [])
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                self._send(400, b'{"ok":false,"error":"invalid_content_length"}', "application/json; charset=utf-8")
                return
            content_length = int(lengths[0])
            max_body = 512 if relay_path == machine_resources.CLOSE_PATH else _PEER_RELAY_MAX_POST_BYTES
            if content_length > max_body:
                self._send(413, b'{"ok":false,"error":"payload_too_large"}', "application/json; charset=utf-8")
                return
            body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
            if len(body_bytes) != content_length:
                self._send(400, b'{"ok":false,"error":"truncated_request_body"}', "application/json; charset=utf-8")
                return

            if relay_path.startswith("/view/stickers") and not mobile_stickers.trusted(
                    self, write=True, body=body_bytes):
                self.close_connection = True
                self._send(403, b'{"error":"request_denied"}', "application/json")
                return

        req_headers: dict[str, str] = {}
        for hdr in ("X-Orrery-Steer", "X-ORRERY-Mobile-Steer"):
            val = _sanitize_peer_relay_header(self.headers.get(hdr))
            if val is not None:
                req_headers[hdr] = val
        id_vals = self.headers.get_all(_INSTANCE_IDENTITY_HEADER, [])
        if id_vals:
            if id_vals != ["1"] or not _instance_identity_allowed(method, relay_path):
                self._send(400, b'{"ok":false,"error":"invalid_request"}', "application/json; charset=utf-8")
                return
            req_headers[_INSTANCE_IDENTITY_HEADER] = "1"
        if method in {"GET", "HEAD"} and relay_path == "/view/conversation/document-media":
            rng = _sanitize_peer_relay_header(self.headers.get("Range"))
            if rng is not None:
                req_headers["Range"] = rng

        timeout = _PEER_RELAY_TIMEOUT
        if machine_request:
            timeout = _PEER_MACHINE_RESOURCE_TIMEOUT
        elif relay_path in _PEER_RELAY_SPAWN_PATHS:
            timeout = _PEER_RELAY_SPAWN_TIMEOUT
        relay = functools.partial(_mtls_peer_relay, cfg, peer, method, target, relay_path,
                                  req_headers, body_bytes, timeout)
        try:
            if machine_request:
                response = _with_peer_relay_deadline(timeout, lambda connected: relay(connected=connected))
            else:
                response = relay()
            status, ctype, raw_resp, extra_headers, head_len = response
        except (OSError, ssl.SSLError, http.client.HTTPException, TimeoutError, _PeerSnapshotError):
            if method == "POST" and relay_path == "/view/spawn":
                self._send(504, b'{"state":"unknown","reason":"Launch unconfirmed. Check the destination before retrying."}',
                           "application/json")
                return
            self._send(503, b'{"ok":false,"error":"peer_relay_unavailable"}', "application/json; charset=utf-8")
            return

        if method == "GET" and relay_path == "/view/spawn" and status in (404, 503):
            try:
                failure = json.loads(raw_resp)
            except ValueError:
                failure = {}
            if status == 404 or isinstance(failure, dict) and failure.get("error") == "mobile_relay_unavailable":
                self._send(status, b'{"error":"launch_disabled","reason":"Check the destination Telemetry version and Settings > Phone access."}',
                           "application/json")
                return

        if machine_request and status == 404:
            try:
                failure = json.loads(raw_resp)
            except ValueError:
                failure = None
            if not (relay_path == machine_resources.CLOSE_PATH and isinstance(failure, dict)
                    and failure.get("error") == "browser_not_found"):
                self._send(404, b'{"ok":false,"error":"machine_resources_unsupported"}',
                           "application/json; charset=utf-8")
                return

        if status == 200 and relay_path == "/api/agent-role":
            key = _peer_cache_key(cfg, peer)
            with _PEER_SNAPSHOT_LOCK:
                _PEER_SNAPSHOT_CACHE.pop(key, None)

        if not _peer_relay_content_type_allowed(relay_path, ctype):
            self._send(502, b'{"ok":false,"error":"peer_relay_content_type"}', "application/json; charset=utf-8")
            return

        self.send_response(status)
        self.send_header("Content-Type", ctype)
        length_val = head_len if (method == "HEAD" and head_len is not None) else str(len(raw_resp))
        self.send_header("Content-Length", length_val)
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", _PEER_RELAY_RESPONSE_CSP)
        for key, value in extra_headers:
            self.send_header(key, value)
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(raw_resp)

    def _phone_serve(self):
        def reply(code, payload):
            self._send(code, json.dumps(payload).encode(), 'application/json; charset=utf-8')

        if not _is_wsl():
            reply(404, {'ok': False, 'error': 'serve_unsupported'})
            return
        from ipaddress import ip_address
        host = self.headers.get('Host', '')
        local_hosts = {f'{name}:{self.server.server_port}' for name in ('localhost', '127.0.0.1', '[::1]')}
        origin = self.headers.get('Origin')
        posting = self.command == 'POST'
        if (not ip_address(self.client_address[0]).is_loopback or host not in local_hosts
                or not _same_origin_request(self)
                or (posting or origin is not None) and origin != f'http://{host}'):
            self.close_connection = True
            reply(403, {'ok': False, 'error': 'serve_local_browser_required'})
            return
        if self.path != '/api/mobile-serve':
            self.close_connection = True
            reply(400, {'ok': False, 'error': 'serve_request_invalid'})
            return
        try:
            from dashboard import mobile_serve
        except ModuleNotFoundError:
            import mobile_serve
        if not posting:
            reply(200, mobile_serve.preview())
            return
        lengths = self.headers.get_all('Content-Length', [])
        if (self.headers.get_content_type() != 'application/json' or self.headers.get('Transfer-Encoding')
                or len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,3}', lengths[0])
                or not 0 < int(lengths[0]) <= 256):
            self.close_connection = True
            reply(400, {'ok': False, 'error': 'serve_confirmation_invalid'})
            return
        try:
            body = json.loads(self.rfile.read(int(lengths[0])))
        except ValueError:
            reply(400, {'ok': False, 'error': 'serve_confirmation_invalid'})
            return
        result = mobile_serve.confirm(body)
        reply(200 if result['ok'] else 409, result)

    def parse_request(self):
        self._legacy_origins = frozenset()
        if not super().parse_request():
            return False
        path = urlparse(self.path).path
        if path.startswith("/api/computer-use") and path in _screen_http().PATHS:
            try:
                _screen_http().admit(self, path, _env_path("AGENTSTACK_HOME", "~/.agentstack"))
                return True
            except Exception as exc:
                self.close_connection = True
                self._global_failure(exc)
                return False
        try:
            self._legacy_origins = legacy_http_admission.admit(
                self.headers, self.path, self.server.server_port,
                os.environ.get(legacy_http_admission.SETTING, ""))
            return True
        except ValueError:
            # Close before reading a body: its bytes must never become a
            # subsequent keep-alive request after an admission failure.
            self.close_connection = True
            self.send_error(403, "Untrusted dashboard authority")
            return False

    def _global_failure(self, exc):
        reason=str(exc)
        if not re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}',reason):reason='GLOBAL_BACKEND_UNAVAILABLE'
        status=getattr(exc,'status',None) or ({'QUERY_INVALID':400,'CURSOR_INVALID':400,
            'UI_VIEWPOINT_REQUIRED':400,'NAME_INVALID':400,'CLIENT_NAME_INVALID':400,
            'TARGET_UNAVAILABLE':404,'MESSAGE_UNAVAILABLE':404,
            **dict.fromkeys(('NAME_CONFLICT','OWNER_REQUIRED','REGISTRATION_PENDING_CONFLICT',
                'REGISTRATION_OWNER_CONFLICT','EXISTING_IDENTITY_REQUIRED','EXISTING_CLIENT_REQUIRED',
                'CLIENT_SELECTION_REQUIRED','CLIENT_ROOT_IS_CHILD','REGISTRATION_OWNERSHIP_VERIFIED_RETRY_REQUIRED'),409)}.get(reason,503))
        self._send(status,json.dumps({'ok':False,'reason':reason}).encode(),'application/json; charset=utf-8')

    def _serve_portrait(self, nm, hi):
        fp = _portrait_file(nm, hi)
        if not fp:
            if not re.fullmatch(r"[A-Za-z][A-Za-z ._-]{0,23}", nm or ""):
                self._send(404, b"no portrait", "text/plain")
                return
            img = _portrait_fallback(nm, hi)
            self._send(200, img, "image/svg+xml")
            return
        try:
            with open(fp, "rb") as f:
                img = f.read()
        except OSError:
            self._send(404, b"missing", "text/plain")
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(img)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(img)

    def log_message(self, *a):  # サイレント
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        if (self.command == "POST" and self.path != "/api/mobile-stickers"
                and self.path.partition("?")[0] not in _DISPLAY_NEUTRAL_POSTS
                and not self.path.startswith(_PEER_RELAY_PREFIX)):
            # Before the client can see the answer: its next GET must not be
            # served a roster computed before the operation.
            invalidate_display_reuse()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        if ctype.startswith("text/html"):
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _display_answer(self, reuse, key, compute, *, project=None):
        """Get a display result, or send 503 if a cold follower waits too long."""
        try:
            return project() if project is not None else reuse.get(key, compute)
        except _DisplayBusy:
            body = b'{"error":"busy","retry":true}'
            self.send_response(503)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Retry-After", "1")
            self.end_headers()
            self.wfile.write(body)
            return None

    def do_HEAD(self):
        path = urlparse(self.path).path
        if path in THEME_ASSETS:
            self.do_GET()
        elif self.path.startswith(_PEER_RELAY_PREFIX):
            self._handle_peer_relay("HEAD")
        else:self.send_error(501,'Unsupported method')

    def do_GET(self):
        path = urlparse(self.path).path
        if (path.startswith("/api/fs/") and
                self.headers.get("Sec-Fetch-Site", "").strip().lower() == "cross-site"):
            self._send(403, b'{"error":"cross_origin_fs_request"}', "application/json")
            return
        if path == '/api/mobile-serve':
            self._phone_serve()
            return
        if path.startswith("/api/computer-use") and path in _screen_http().PATHS:
            _screen_http().respond(self, path, RUNTIME_DIR, HOOKS_DIR)
            return
        # Catalog discovery may invoke an authenticated local CLI in every
        # runtime mode, including fresh; reject foreign pages before routing.
        if path == "/api/spawn-names" and not _same_origin_request(self):
            self._send(403, b'{"error":"cross_origin_spawn_names_request"}',
                       "application/json; charset=utf-8")
            return
        if path == "/api/spawn-workspace":
            query = parse_qs(urlparse(self.path).query)
            if not _same_origin_request(self):
                status, payload = 403, {'error': 'cross_origin_spawn_workspace_request'}
            elif set(query) != {'provider', 'dir'} or any(len(values) != 1 for values in query.values()):
                status, payload = 400, {'error': 'invalid_spawn_workspace_request'}
            else:
                status, payload = 200, {'allowed': _spawn_workspace_allowed(query['provider'][0], query['dir'][0])}
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")
            return
        if path == machine_resources.GET_PATH:
            if not machine_resources.SUPPORTED:
                self._send(404, b'{"ok":false,"error":"machine_resources_unsupported"}', "application/json; charset=utf-8")
            else:
                payload = _MACHINE_RESOURCES.snapshot()
                self._send(200, json.dumps(payload).encode(), "application/json; charset=utf-8")
            return
        if path == "/":
            try:
                with open(INDEX_HTML, "rb") as f:
                    self._send(
                        200,
                        _render_dashboard_index(f.read()),
                        "text/html; charset=utf-8",
                    )
            except FileNotFoundError:
                self._send(500, b"index.html missing", "text/plain")
        elif path == "/assets/deepseek.svg" and not _dsh_enabled():
            self._send(404, b"not found", "text/plain")
        elif path in THEME_ASSETS:
            asset_path, content_type = THEME_ASSETS[path]
            try:
                if os.path.islink(asset_path):
                    raise FileNotFoundError
                with open(asset_path, "rb") as file:
                    self._send(200, file.read(), content_type)
            except FileNotFoundError:
                self._send(404, b"theme asset missing", "text/plain")
        elif path == "/api/quotas":
            # A cold read can start an authenticated provider process. Reject a
            # cross-origin browser request before any provider refresh begins.
            if not _same_origin_request(self):
                self._send(403, b'{"error":"cross_origin_quota_request"}',
                           "application/json; charset=utf-8")
                return
            body = json.dumps(QUOTA_SERVICE.read_all(), ensure_ascii=False,
                              separators=(",", ":")).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif path == "/api/connections":
            try:
                from dashboard.connection_efforts import view as _connections_view
            except ModuleNotFoundError:
                from connection_efforts import view as _connections_view
            try:
                rows = _connections_view(os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"))
            except ValueError as exc:
                self._send(409, json.dumps({"connections": [], "error": str(exc)}).encode(),
                           "application/json; charset=utf-8")
                return
            self._send(200, json.dumps({"connections": rows}).encode(),
                       "application/json; charset=utf-8")
        elif path == "/api/version":
            version = _resolve_version()
            # "api" is the compatibility generation for programs using this
            # API (ORRERY cockpit): raise it only when something they rely on
            # is added or changes meaning; record it in a changelog.d fragment.
            # Managed this way from 2 on; every earlier release reported 1.
            try:
                payload = {"name": "orrery-telemetry", "version": version, "api": API_GENERATION,
                           "session_action_revision": True, "resume_target_proof": True,
                           "effort_change": True, "connection_efforts": True,
                           "machine_resources": machine_resources.SUPPORTED, **_roster_scope()}
            except sqlite3.Error:
                self._send(503, b'{"error":"mail_instance_scope_unavailable"}', "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/mobile-portrait":
            import ipaddress
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                self._send(403,b'portrait unavailable','text/plain');return
            query=parse_qs(urlparse(self.path).query,keep_blank_values=True)
            if set(query)!={'name'} or len(query['name'])!=1:
                self._send(400,b'portrait unavailable','text/plain');return
            status,body,mime=mobile_portrait_payload(query['name'][0])
            self._send(status,body,mime)
        elif path in {'/api/mobile-message','/api/mobile-mail-page','/api/mobile-cache-page'}:
            import ipaddress
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                self._send(403,b'{"error":"loopback_only"}','application/json; charset=utf-8');return
            route={'/api/mobile-message':'message','/api/mobile-mail-page':'page','/api/mobile-cache-page':'cache'}[path]
            query=parse_qs(urlparse(self.path).query,keep_blank_values=True)
            status,payload=mobile_mail_content_payload(route,query)
            self._send(status,json.dumps(payload).encode(),'application/json; charset=utf-8')
        elif path == "/api/mobile-mail":
            import ipaddress
            if not ipaddress.ip_address(self.client_address[0]).is_loopback:
                self._send(403, b'{"status":"unavailable","error":"loopback_only"}', "application/json; charset=utf-8")
                return
            q = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            if set(q) - {"window"} or len(q.get("window", [])) > 1:
                status, payload = 400, {"status": "unavailable", "error": "invalid_window"}
            else:
                status, payload = mobile_mail_payload(q.get("window", ["day"])[0])
            self._send(status, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/spawn-names":
            try:
                models_only = parse_qs(urlparse(self.path).query).get("view") == ["models"]
                catalog = spawn_names_payload(models_only=True) if models_only else spawn_names_payload()
                self._send(200, json.dumps(catalog).encode(), "application/json; charset=utf-8")
            except ValueError as e:
                self._send(503, json.dumps({"ok": False, "error": str(e)}).encode(), "application/json; charset=utf-8")
        elif path == "/api/browser-profiles":
            self._send(200, json.dumps({"profiles": _browser_profiles_cached(),
                                        "ego": _browser_ego_state(profile_status=True)}).encode(),
                       "application/json; charset=utf-8")
        elif path == "/api/browser-prefs":
            payload = {**_browser_prefs(), "managed_personal_browser": _managed_personal_browser_supported()}
            self._send(200, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/name-status":
            query = parse_qs(urlparse(self.path).query)
            name = (query.get("name") or [""])[0]
            self._send(200, json.dumps({"name": name, "status": _spawn_name_status(name)}).encode(), "application/json; charset=utf-8")
        elif path == "/api/suggest-name":
            query = parse_qs(urlparse(self.path).query)
            scientist = (query.get("scientist") or [""])[0]
            if query.get("choices") == ["1"]:
                choices = suggest_spawn_adjectives(scientist)
                ok = choices is not None
                payload = {"adjectives": choices} if ok else {"error": "name availability could not be verified"}
            else:
                name = suggest_spawn_name(scientist)
                ok = bool(name)
                payload = {"name": name} if ok else {"error": "no available name found"}
            self._send(200 if ok else 409, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/fs/dirs":
            try:
                payload = _spawn_directory_suggestions_query(urlparse(self.path).query)
            except ValueError:
                self._send(400, b'{"error":"QUERY_INVALID"}', "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/fs/dir-search":
            try:
                payload = _spawn_directory_search_query(urlparse(self.path).query)
            except ValueError:
                self._send(400, b'{"error":"QUERY_INVALID"}', "application/json; charset=utf-8")
            else:
                self._send(200, json.dumps(payload).encode(), "application/json; charset=utf-8")
        elif path == "/api/agents":
            try:
                _roster_scope()
            except sqlite3.Error:
                self._send(503, b'{"error":"mail_instance_scope_unavailable"}', "application/json; charset=utf-8")
                return
            q = parse_qs(urlparse(self.path).query)
            history_days = _parse_history_days((q.get("days") or [""])[0])
            scope = (q.get("scope") or [""])[0]
            rotation = (q.get("scope") == ["live"] and os.name != "nt"
                        and self.headers.get_all(context_rotation_evidence.HEADER) == ["1"]
                        and _same_origin_request(self))
            # The ordinary scopes share one roster observation for this window.
            # A live-first request can defer historical card details.
            reuse = _AGENTS_ROTATION_REUSE if rotation else _AGENTS_REUSE
            body = self._display_answer(
                reuse, _roster_reuse_key(reuse, history_days, scope), None,
                project=lambda: _roster_response_body(
                    reuse, history_days, scope, rotation=rotation, startup=_turn_stall_startup),
            )
            if body is not None:
                if DB_PATH and "X-Orrery-Stickers" in self.headers:
                    try:
                        from dashboard import mobile_stickers
                    except ModuleNotFoundError:
                        import mobile_stickers
                    body = mobile_stickers.with_summary(self, body, _db)
                self._send(200, body, "application/json; charset=utf-8")
        elif path == "/api/peer-snapshot":
            payload = _peer_snapshot_payload()
            similarity.observe(payload)
            self._send(
                200,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                "application/json; charset=utf-8",
            )
        elif path == "/api/peer-style":
            self._handle_peer_style("GET")
        elif self.path.startswith(_PEER_RELAY_PREFIX):
            self._handle_peer_relay("GET")
        elif _HISTORY_BINDING_PATH.fullmatch(path):
            # One agent's conversation binding for the cockpit's History
            # reader: the live roster's verdict without the roster (API 36).
            name = path[len("/api/agents/"):-len("/history-binding")]
            if not _valid(name):
                self._send(404, b'{"ok":false,"error":"agent_unavailable"}', "application/json; charset=utf-8")
                return
            row = history_binding_row(name)
            if row is None:
                self._send(404, b'{"ok":false,"error":"agent_unavailable"}', "application/json; charset=utf-8")
            else:
                if parse_qs(urlparse(self.path).query).get("usage") == ["1"]:
                    row = {**row, "efficient_file_io": _efficient_file_io_flag(name),
                           "usage": conversation_usage.read(row)}
                self._send(200, json.dumps({"ok": True, "agent": row}, ensure_ascii=False).encode(),
                           "application/json; charset=utf-8")
        elif path == "/api/spawn-status":
            q = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            name = (q.get("name") or [""])[0]
            status = ({"ok": False, "error": "attempt status is no longer supported; query by name",
                       "error_code": "unsupported_attempt"} if "attempt_id" in q
                      else spawn_launch_status(name) if name else spawn_launch_statuses())
            self._send(
                200 if status.get("ok") else 404,
                json.dumps(status, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/custom-portraits":
            self._send(
                200,
                json.dumps(
                    _custom_portrait_map(),
                    ensure_ascii=False,
                    separators=(",", ":"),
                ).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/graph":
            q = parse_qs(urlparse(self.path).query)
            show_all = (q.get("all") or ["0"])[0] in ("1", "true")
            try:
                days = float((q.get("days") or ["4"])[0])
            except ValueError:
                days = 4.0
            # spawn_only=1: for callers that only need the parent/child
            # lineage.  The ORRERY cockpit is one — it was pulling the full
            # node+edge payload every 6s just to read `spawn` out of it.
            spawn_only = (q.get("spawn_only") or ["0"])[0] in ("1", "true")
            key = ("graph", days, show_all, spawn_only)

            def compute_graph():
                return json.dumps(_graph_response(days, show_all, spawn_only),
                                  ensure_ascii=False).encode()

            try:
                if _INSTANCE_SCOPE is not None:
                    # Verify the current DB even when the HTTP projection is cached.
                    _roster_scope()
                body = self._display_answer(_GRAPH_REUSE, key, compute_graph)
            except sqlite3.Error:
                self._send(503, b'{"error":"mail_instance_scope_unavailable"}', "application/json; charset=utf-8")
                return
            if body is not None:
                name = (q.get("similar_to") or [""])[0]
                mode = q.get("similarity")
                if not spawn_only and (name or mode in (["1"], ["only"])):
                    body = similarity.answer(body, name, only=mode == ["only"])
                self._send(
                    200,
                    body,
                    "application/json; charset=utf-8",
                )
        elif path == "/api/history":
            q = parse_qs(urlparse(self.path).query)
            sess = (q.get("session") or [""])[0]
            try:
                lim = int((q.get("limit") or ["220"])[0])
            except ValueError:
                lim = 220
            payload = history_payload(sess, lim)
            self._send(
                200 if payload.get("ok") else 400,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/agent-history":
            # Task E: 単一 agent の sparkline (?name=)
            # Task G: 複数 agent union replay  (?names=A,B,C)
            # Task G+: hours 省略時は events range に auto-fit
            q = parse_qs(urlparse(self.path).query)
            nm = (q.get("name") or [""])[0]
            names_raw = (q.get("names") or [""])[0]
            hrs_raw = (q.get("hours") or [""])[0]
            if hrs_raw == "":
                hrs = None
            else:
                try:
                    hrs = int(hrs_raw)
                except ValueError:
                    hrs = 24
            pane_raw = (q.get("include_pane_states") or [""])[0].lower()
            include_pane = pane_raw in ("1", "true", "yes", "on")
            if names_raw:
                names_lst = [s.strip() for s in names_raw.split(",") if s.strip()]
                payload = agent_history_payload(
                    hours=hrs, names=names_lst,
                    include_pane_states=include_pane,
                )
            else:
                payload = agent_history_payload(
                    name=nm, hours=hrs,
                    include_pane_states=include_pane,
                )
            self._send(
                200 if payload.get("ok") else 400,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/edge-messages":
            q = parse_qs(urlparse(self.path).query)
            a = (q.get("a") or [""])[0]
            b = (q.get("b") or [""])[0]
            try:
                lim = int((q.get("limit") or ["60"])[0])
            except ValueError:
                lim = 60
            payload = edge_messages_payload(a, b, lim)
            self._send(
                200 if payload.get("ok") else 400,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/mail/topic":
            # Strict like the newer reads: known keys once each, plain decimal numbers. A mistyped key
            # (before= for before_id) would otherwise page the newest messages forever.
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            numbers = {}
            try:
                if not set(query) <= _TOPIC_QUERY_KEYS or any(len(values) != 1 or values[0] == "" for values in query.values()):
                    raise ValueError("QUERY_INVALID")
                for key in ("limit", "before_id", "after_id"):
                    if key in query:
                        raw = query[key][0]
                        if re.fullmatch(r"[0-9]{1,19}", raw) is None or int(raw) > _SQLITE_INT_MAX:
                            raise ValueError("QUERY_INVALID")
                        numbers[key] = int(raw)
            except ValueError:
                self._send(400, b'{"ok":false,"error":"QUERY_INVALID"}', "application/json; charset=utf-8")
                return
            try:  # in instance scope, the read's one connection checks the instance first
                payload = topic_messages_payload((query.get("topic") or [""])[0], **numbers)
            except sqlite3.Error:
                self._send(503, b'{"error":"mail_instance_scope_unavailable"}', "application/json; charset=utf-8")
                return
            self._send(
                200 if payload.get("ok") else 503 if payload.get("unavailable") else 400,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/messages-since":
            q = parse_qs(urlparse(self.path).query)
            try:
                since = int((q.get("since") or ["0"])[0])
            except ValueError:
                since = 0
            try:
                lim = int((q.get("limit") or ["80"])[0])
            except ValueError:
                lim = 80
            payload = messages_since_payload(since, lim)
            self._send(
                200,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/annotations":
            self._send(
                200,
                json.dumps({"ok": True, "annotations": _annotations()},
                           ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/deliverables":
            q = parse_qs(urlparse(self.path).query)
            ag = (q.get("agent") or [""])[0]
            items = _deliverables_index().get(ag, []) if ag else []
            vault_name = os.path.basename(os.path.normpath(VAULT)) if VAULT else ""
            self._send(
                200,
                json.dumps(
                    {"ok": True, "agent": ag, "vault": vault_name, "items": items[:25]},
                    ensure_ascii=False,
                ).encode(),
                "application/json; charset=utf-8",
            )
        elif path.startswith("/assets/"):
            # 静的アセット配信。assets/ 直下の安全な拡張子のみ許可（path traversal 防止）。
            fname = path[len("/assets/"):]
            if "/" in fname or ".." in fname or not fname:
                self._send(404, b"not found", "text/plain")
                return
            if not (fname.endswith(".svg") or fname.endswith(".png")):
                self._send(404, b"not found", "text/plain")
                return
            fp = os.path.join(HERE, "assets", fname)
            try:
                with open(fp, "rb") as f:
                    data = f.read()
            except OSError:
                self._send(404, b"missing", "text/plain")
                return
            ct = "image/svg+xml" if fname.endswith(".svg") else "image/png"
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(data)
        elif path == "/portrait":
            q = parse_qs(urlparse(self.path).query)
            nm = (q.get("name") or [""])[0]
            hi = (q.get("hi") or ["0"])[0] in ("1", "true")
            self._serve_portrait(nm, hi)
        elif path == "/api/term":
            q = parse_qs(urlparse(self.path).query)
            sess = (q.get("session") or [""])[0]
            try:
                ln = int((q.get("lines") or ["500"])[0])
            except ValueError:
                ln = 500
            payload = term_capture(sess, ln)
            self._send(
                200 if payload.get("ok") else 400,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/wsl-anchor":
            payload = wsl_anchor_status()
            self._send(
                200,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        elif path == "/api/mail-watcher-health":
            payload = mail_watcher_health()
            self._send(
                200,
                json.dumps(payload, ensure_ascii=False).encode(),
                "application/json; charset=utf-8",
            )
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        try:
            self._do_post()
        finally:
            if (not self.path.startswith(_PEER_RELAY_PREFIX)
                    and self.path.partition("?")[0] not in {
                        "/api/agent-role", "/api/mobile-stickers", *_DISPLAY_NEUTRAL_POSTS}):
                # Local operations can reply without using _send.
                invalidate_display_reuse()

    def _do_post(self):
        path = urlparse(self.path).path
        if path == "/api/mobile-stickers":
            try:
                from dashboard import mobile_stickers
            except ModuleNotFoundError:
                import mobile_stickers
            mobile_stickers.internal(self, DB_PATH, _db, _deliver_sticker)
            return
        close_browser = path == machine_resources.CLOSE_PATH
        if close_browser and not machine_resources.SUPPORTED:
            self._send(404, b'{"ok":false,"error":"machine_resources_unsupported"}', "application/json; charset=utf-8")
            return
        if close_browser and not _is_loopback_client(self.client_address[0]):
            self.close_connection = True
            self._send(403, b'{"ok":false,"error":"loopback_required"}', "application/json; charset=utf-8")
            return
        if path == '/api/mobile-serve':
            self._phone_serve()
            return
        if path.startswith("/api/computer-use") and path in _screen_http().PATHS:
            _screen_http().respond(self, path, RUNTIME_DIR, HOOKS_DIR)
            return
        if self.path.startswith(_PEER_RELAY_PREFIX):
            self._handle_peer_relay("POST")
            return
        if path == "/api/peer-style":
            self._handle_peer_style("POST")
            return
        if not close_browser and path != "/api/browser-prefs" and path not in (
                        "/api/jump", "/api/kill", "/api/exit",
                        "/api/annotate", "/api/agent-role", "/api/spawn", "/api/peer-spawn", "/api/reactivate",
                        "/api/jserr", "/api/wsl-anchor/lease", "/api/connection-efforts"):
            self._send(404, b"not found", "text/plain")
            return

        # All POST endpoints mutate local tmux/agent state.  Browsers must prove
        # same-origin, while CLI clients remain usable by omitting both browser
        # provenance headers.  Requiring JSON prevents simple-form CSRF.
        content_type = self.headers.get_content_type().lower()
        if content_type != "application/json":
            self._send(
                415,
                json.dumps({"ok": False,
                            "error": "Content-Type must be application/json"}).encode(),
                "application/json; charset=utf-8",
            )
            return
        origin = (self.headers.get("Origin") or "").strip()
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if origin or fetch_site:
            if ((origin and not legacy_http_admission.origin_matches(origin, self._legacy_origins))
                    or (fetch_site and fetch_site != "same-origin")):
                self.close_connection = True
                self._send(
                    403,
                    json.dumps({"ok": False,
                                "error": "cross-origin POST rejected"}).encode(),
                    "application/json; charset=utf-8",
                )
                return
        try:
            if close_browser or path in {"/api/agent-role", "/api/peer-spawn"}:
                limit = 1024 * 1024 if path == "/api/peer-spawn" else 131072
                lengths=self.headers.get_all('Content-Length',[])
                if (len(lengths)!=1 or not lengths[0].isascii() or not lengths[0].isdigit()
                        or not 0<int(lengths[0])<=(512 if close_browser else limit)
                        or self.headers.get('Transfer-Encoding')):
                    self.close_connection=True
                    self._send(400,b'{"ok":false,"error":"invalid_body_length"}','application/json; charset=utf-8')
                    return
            n = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            self._send(
                400,
                json.dumps({"ok": False,
                            "error": "invalid Content-Length"}).encode(),
                "application/json; charset=utf-8",
            )
            return
        raw = self.rfile.read(n) if n else b""
        try:
            body = json.loads(raw or b"{}")
        except (TypeError, ValueError):
            self._send(
                400,
                json.dumps({"ok": False, "error": "invalid JSON body"}).encode(),
                "application/json; charset=utf-8",
            )
            return
        if not isinstance(body, dict):
            self._send(
                400,
                json.dumps({"ok": False,
                            "error": "JSON body must be an object"}).encode(),
                "application/json; charset=utf-8",
            )
            return
        if path == "/api/peer-spawn":
            if not _is_loopback_client(self.client_address[0]) or origin or fetch_site:
                self._send(403, b'{"error":"request_denied"}', "application/json")
                return
            status, result = _peer_spawn(raw, body)
            self._send(status, json.dumps(result, ensure_ascii=False).encode(), "application/json")
            return
        if close_browser:
            browser_id = body.get("id")
            if set(body) != {"id"} or not isinstance(browser_id, str) or not re.fullmatch(r"[a-f0-9]{64}", browser_id):
                status, error = 400, "invalid_browser_id"
            else:
                status, error = _MACHINE_RESOURCES.close(browser_id)
            result = {"ok": False, "error": error} if error else {"ok": True, "state": "signal_sent"}
            self._send(status, json.dumps(result).encode(), "application/json; charset=utf-8")
            return
        if path == "/api/connection-efforts":
            try:
                from dashboard.connection_efforts import save as _connections_save
            except ModuleNotFoundError:
                from connection_efforts import save as _connections_save
            connection = body.get("connection")
            payload = body.get("efforts")
            try:
                saved = _connections_save(os.environ.get("AGENTSTACK_MANAGED_SPAWN_CONFIG"),
                                          connection, payload)
            except (ValueError, OSError) as exc:
                self._send(400, json.dumps({"ok": False, "error": str(exc)}).encode(),
                           "application/json; charset=utf-8")
                return
            self._send(200, json.dumps({"ok": True, "connection": saved}).encode(),
                       "application/json; charset=utf-8")
            return
        if path == "/api/browser-prefs":
            if not _same_origin_request(self):
                self._send(403, b'{"ok":false,"error":"cross_origin_browser_prefs"}',
                           "application/json; charset=utf-8")
                return
            try:
                status, result = _patch_browser_prefs(body)
            except OSError:
                status, result = 500, {"ok": False, "error": "browser_prefs_write_failed"}
            self._send(status, json.dumps(result).encode(),
                       "application/json; charset=utf-8")
            return
        if path == "/api/spawn":
            result = do_spawn_held(body)
            if not result.get("ok") and "failure" not in result:
                result = _spawn_failure_noted(
                    str(result.get("child_name") or body.get("name") or ""),
                    str(result.get("provider") or body.get("provider") or ""), result)
                if result["failure"]["stage"] == "settings":
                    result.update(_spawn_correction(body, result))
            if result.get("ok"):
                status = 202 if result.get("managed") else 200
            else:
                status = 409 if result.get("error_code") in ("profile_busy", "attempt_conflict") else 400
            self._send(status, json.dumps(result, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")
            return
        if path == "/api/agent-role":
            if not _is_loopback_client(self.client_address[0]):
                self._send(403, b'{"ok":false,"error":"loopback_only"}', "application/json; charset=utf-8")
                return
            status, result = _update_agent_role(body)
            self._send(status, json.dumps(result, ensure_ascii=False).encode(),
                       "application/json; charset=utf-8")
            return
        session = body.get("session", "")
        if path == "/api/jump":
            if "effort" in body:
                if any(key in body for key in ("permission", "check_only", "base", "tools",
                                               "resume_expected", "open")):
                    result = {"ok": False, "error": "effort cannot be combined with a resume"}
                elif body.get("runtime_mode") not in (None, "legacy"):
                    result = {"ok": False, "error": "Effort changes require a standard CLI agent"}
                else:
                    result = apply_effort_change(session, body["effort"], body.get("expected_start"))
            elif "resume_expected" in body and body.get("runtime_mode") not in (None, "legacy"):
                result = {"ok": False, "error": "Stopped conversation proof requires a standard CLI agent"}
            elif ("permission" in body or "check_only" in body) and body.get("runtime_mode") not in (None, "legacy"):
                result = {"ok": False, "error": "Permission changes require a standard CLI agent"}
            elif "model" in body and body.get("runtime_mode") not in (None, "legacy"):
                result = {"ok": False, "error": "A model change requires a standard CLI agent"}
            elif body.get('runtime_mode') == 'global':
                result = global_child_resume(body)
            elif "open" in body and type(body["open"]) is not bool:
                result = {"ok": False, "error": "open must be a boolean"}
            else:
                options = {key: body[key] for key in
                           ("model", "base", "tools", "permission", "check_only", "expected_start", "resume_expected")
                           if key in body}
                if "open" in body:
                    options["open_terminal"] = body["open"]
                result = do_jump(session, **options)
                if result.get("action") == "resumed" or result.get("resume_confirmation_pending"):  # Either way it is open.
                    # The Mail watcher adds one line to the first notice after this.
                    _tmux_run(["set-option", "-t", f"={session}:", "@orrery-resumed", "1"], capture_output=True)
        elif path == "/api/exit":
            if "history_session_id" in body and body.get("runtime_mode") not in (None, "legacy"):
                result = {"ok": False, "error": "Permission changes require a standard CLI agent"}
            else:
                result = do_exit(session, **{key: body[key] for key in ("history_session_id", "expected_start") if key in body})
        elif path == "/api/annotate":
            # 役割ラベルの upsert/削除。name は session でも name でも受ける。
            nm = body.get("name") or body.get("session") or ""
            result = _write_annotation(nm, **{
                field: body[field] for field in _ANNOT_LIMITS if field in body
            })
        elif path == "/api/jserr":
            result = _log_js_error(body)
        elif path == "/api/wsl-anchor/lease":
            result = wsl_anchor_page_lease(body)
        elif path == "/api/reactivate":
            result = do_reactivate(session)
        else:
            mode = body.get("mode", "both")
            result = do_kill(session, mode)
        self._send(
            (200 if result.get("ok") else 409 if result.get("error_code") in ("profile_busy", "attempt_conflict") else 400),
            json.dumps(result, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
        )


# --------------------------------------------------------------------------- #
# do_reactivate — 生きているのに retired にされた agent を受信可能に戻す。
#
# ORRERY Mail は 24 時間無活動の agent を毎時 retire する。終了した session に
# は妥当な掃除だが、**生きたまま idle だった常駐 agent**（司令塔・監視役）も
# 一緒に retire される。そして retired agent は送信と自分の inbox 読取は
# 素通りし、**受信だけが黙って拒否される** ので、本人も人間も気づけない。
# 他 agent のメールが bounce して初めて分かる。
#
# resume はこれを直せない。resume は「tmux が無い = 終了済み」を前提にした
# 復元路で、生きた session に当てても attach するだけで再登録は走らない。
# 直すには会話を捨てて再起動するしかなかった。
#
# ここは dashboard にしかできない仕事である。tmux が生きているかどうかを
# 知っているのは ORRERY Mail ではなくこちら側だから。自動では戻さない:
# 黙って直すのは、今日一日で 4 つの形で踏んだ失敗そのものなので。
# --------------------------------------------------------------------------- #
def _deliver_sticker(project, name, request_id, resolution):
    credential = _runtime_agent_token(name)
    if not credential:
        raise ValueError("sender_unavailable")
    result = _mcp_call("send_sticker", dict(project_key=project, sender_name=name,
        sender_token=credential, request_id=request_id, question="Resolve", resolution=resolution),
        require_sender_token=True, timeout=8)
    data = result.get("data")
    return (result.get("ok") and isinstance(data, dict) and data.get("verified_sender") is True
            and data.get("status") == "resolved")


def _mail_web_url(path: str) -> str:
    """ORRERY Mail の web API を、設定済み endpoint と同じ host:port で叩く。

    以前は特定の localhost port を直書きしていた。既定ポートで動いている
    限り正しく、それ以外では retire が黙って失敗する——「動いている環境では
    気づけない」種類の前提で、今日直したものと同じ形である。MCP endpoint が
    どこを指しているかは分かっているので、そこから導く。
    """
    base = MCP_HTTP_URL or "http://127.0.0.1:18765/mcp"
    parts = urllib.parse.urlsplit(base)
    return urllib.parse.urlunsplit((parts.scheme or "http", parts.netloc, path, "", ""))


def do_reactivate(session: str) -> dict:
    if not _valid(session):
        return {"ok": False, "error": "invalid session name"}
    if not _has_retired_at():
        return {"ok": False,
                "error": "this ORRERY Mail has no retired_at column; "
                         "nothing can be retired on it"}
    project_key = _project_key()
    if not project_key:
        return {"ok": False,
                "error": "AGENTSTACK_PROJECT_KEY or AGENTSTACK_VAULT is not configured"}
    if not _has_session(session):
        return {"ok": False,
                "error": f"agent '{session}' has no live tmux session; "
                         "use resume to restore a finished one"}
    con = None
    try:
        con = _db()
        con.row_factory = sqlite3.Row
        row = con.execute(
            "SELECT a.id, a.retired_at FROM agents a "
            "JOIN projects p ON a.project_id=p.id "
            "WHERE a.name=? AND p.human_key=?",
            (session, project_key),
        ).fetchone()
    except Exception as e:
        return {"ok": False, "error": f"failed to read agent record: {e}"}
    finally:
        if con is not None:
            con.close()
    if row is None:
        return {"ok": False, "error": f"agent '{session}' not found in ORRERY Mail"}
    if not row["retired_at"]:
        return {"ok": False, "error": f"agent '{session}' is not retired"}

    # ORRERY Mail publishes `unretire_agent` as an MCP tool (loopback callers
    # need no registration token). The former third-party mail UI's
    # `/mail/api/unretire-agent` route does not exist on ORRERY Mail, so going
    # through the web API returned 404 while the DB still said retired
    # (2026-09-09, four live children of a Codex parent).
    unretired = _mcp_call(
        "unretire_agent",
        {"project_key": project_key, "agent_name": session},
        timeout=8,
    )
    if not unretired.get("ok"):
        return {
            "ok": False,
            "error": f"unretire request failed: {unretired.get('error')}",
        }
    return {"ok": True, "session": session, "action": "reactivated"}


def _start_supervisor_watchdog():
    supervisor_fd_raw = os.environ.pop("AGENTSTACK_DASHBOARD_SUPERVISOR_FD", "")
    if not supervisor_fd_raw:
        return
    try:
        supervisor_fd = int(supervisor_fd_raw)
    except ValueError:
        return
    if supervisor_fd < 0:
        return

    def _watch_supervisor():
        try:
            while os.read(supervisor_fd, 4096):
                pass
        except OSError:
            pass
        finally:
            try:
                os.close(supervisor_fd)
            except OSError:
                pass
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=_watch_supervisor, daemon=True).start()


def _child_session_live(name: str, boot: float | None) -> bool | None:
    return _child_resume_module().child_session_live(
        pathlib.Path(RUNTIME_DIR), name, boot=boot, tmux_run=_tmux_run,
    )


def _recover_stopped_children() -> None:
    """Repair interrupted children so the dashboard can offer resume again."""
    module = _child_resume_module()
    try:
        retention = int(_env_text("AGENTSTACK_CHILD_RESUME_RETENTION_DAYS", "30"))
    except ValueError:
        return
    boot = module.boot_time()
    # The listing is only a pre-filter. The check before a write must read the
    # live state again, so pass a fresh probe separately; a child resumed while
    # this pass runs must not be retired from the pass-start snapshot.
    sessions = module.tmux_session_names(tmux_run=_tmux_run)

    def is_live_snapshot(name: str) -> bool | None:
        if sessions is None:
            return None
        return module.child_session_live(
            pathlib.Path(RUNTIME_DIR), name, boot=boot, tmux_run=_tmux_run,
            sessions=sessions,
        )

    recovered = module.recover_stopped_children(
        pathlib.Path(RUNTIME_DIR), retention_days=retention, boot=boot,
        is_live=is_live_snapshot,
        is_live_now=lambda name: _child_session_live(name, boot),
    )
    for name, outcome in recovered:
        logging.info("recovered local resume state for stopped child %s (%s)", name, outcome)
        _invalidate_resume_capability_cache(name)


def _start_child_resume_maintenance() -> None:
    """Recover stopped children every 30 seconds and purge expired state hourly."""

    def worker() -> None:
        next_purge = time.monotonic()
        while True:
            try:
                _recover_stopped_children()
            except Exception as exc:  # maintenance must not stop the dashboard
                logging.warning("stopped child resume recovery failed: %s", exc)
            if time.monotonic() >= next_purge:
                next_purge = time.monotonic() + 3600
                try:
                    removed = _child_resume_module().purge_expired(
                        pathlib.Path(RUNTIME_DIR), tmux_run=_tmux_run,
                    )
                    if removed:
                        logging.info("purged expired child resume material (count=%d)", len(removed))
                except Exception as exc:  # maintenance must not stop the dashboard
                    logging.warning("child resume retention maintenance failed: %s", exc)
            time.sleep(30)

    threading.Thread(
        target=worker, name="child-resume-maintenance", daemon=True
    ).start()


def _wsl_anchor_module():
    try:
        from dashboard import wsl_anchor
    except ModuleNotFoundError:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        import wsl_anchor
    return wsl_anchor


_WSL_ANCHOR: dict = {"controller": None}


def _tmux_observed(args: list[str]) -> str | None:
    """tmux output, "" for observed absence, None on failure.

    `_tmux` returns "" for both, and a failed observation must not read as
    "every agent has exited".
    """
    try:
        out = _tmux_run(args, capture_output=True, text=True, timeout=5)
    except Exception:  # noqa: BLE001 - tmux missing now, timeout...: unknown
        return None
    if out.returncode == 0:
        return out.stdout
    err = (out.stderr or "").strip().lower()
    if args[0] == "show-environment":
        # A missing session or server cannot confirm a session's lineage.
        return "" if err == "unknown variable: parent_agent" else None
    # Only "there is no server" is a measurement of nothing running. A socket
    # that exists but cannot be opened (permission denied, ...) is not.
    if err == "no sessions" or err.startswith("no server running on ") or (
        err.startswith("error connecting to ") and "(no such file or directory)" in err
    ):
        return ""
    return None


@_with_registration_batch
def _machine_agents(rows):
    """Join this host's tmux processes to its project or instance roster."""
    complete = True
    has_sessions = False

    def read(args):
        nonlocal complete, has_sessions
        if args[0] == "list-clients" or (args[0] == "list-panes" and not has_sessions):
            return ""
        output = _tmux_observed(args)
        complete &= output is not None
        if args[0] == "list-sessions":
            has_sessions = bool(output)
        return output or ""

    sessions, consistent = _read_tmux_state(read, verify_generation=True)
    index = _batched_registrations()
    if not index or not complete or not consistent:
        return {}, None

    uid = os.getuid()
    names, children = {}, defaultdict(list)
    for row in rows.values():
        if row.uid == uid:
            names[row.pid] = os.path.basename(row.executable).lower()
            children[row.parent].append(row.pid)
    project = _project_key()
    agents = {}
    for (key, name), registration in index.by_project.items():
        if key != project or not _valid(name):
            continue
        session = sessions.get(name, {})
        program = registration["program"] or ""
        kind = "claude" if program.startswith("claude") else "codex"
        match = None
        if program.startswith(("claude", "codex")):
            def match(pid, _name, _program):
                return agent_process.matches_harness(agent_process.argv(pid), kind)
        pid = _agent_process_pid(session.get("pane_pid"), (names, children), program, match=match)
        agents[name] = machine_resources.Agent(name, int(registration["id"]), pid,
                                               rows[pid].started if pid else None)
    return agents, sessions


def _machine_owner_absent(name):
    sessions = _tmux_observed(["list-sessions", "-F", "#{session_name}"])
    return sessions is not None and name not in sessions.splitlines()


def _machine_saturation_claim():
    return Path(RUNTIME_DIR) / "machine-saturation-notified"


def _clear_machine_saturation():
    claim = _machine_saturation_claim()
    for rejected in claim.parent.glob(f"{claim.name}-rejected-*"):
        rejected.unlink(missing_ok=True)
    claim.unlink(missing_ok=True)


def _notify_machine_saturation(values, reasons, heavy, roster):
    claim = _machine_saturation_claim()
    if os.path.lexists(claim):
        return
    agents, sessions = roster
    if not sessions:
        return
    live = {name for name, agent in agents.items() if agent.pid and sessions[name]["mail_disabled"] != "1"}
    parents = {name: sessions[name]["parent_agent"] or _stall_parent(name, _provider_generation(sessions[name]))
               for name in live}
    supervisors = sorted({parent for parent in parents.values() if parents.get(parent) == ""})
    retired = _retired_names(_project_key()) if supervisors else set()
    for name in supervisors:
        rejected = claim.with_name(f"{claim.name}-rejected-{name}")
        if name in retired or rejected.exists():
            continue
        token = _runtime_agent_token(name)
        if not token:
            continue
        # Claim before sending. A lost reply can follow a committed Mail write.
        try:
            fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return
        os.close(fd)
        if rejected.exists():
            # Another notifier may have moved its claim just before our open.
            claim.unlink()
            continue
        summary = ", ".join(reasons)
        readings = json.dumps({key: values[key] for key in (
            "load_per_core", "memory_available_bytes", "tmp_free_bytes")})
        body = (f"Telemetry が機械の飽和を検知しました（{summary}）。\n\n"
                f"観測値 `{readings}`\n\n停止を検討する process と持ち主\n\n{heavy}")
        result = _mcp_call("send_message", dict(project_key=_project_key(), sender_name=name,
            sender_token=token, to=[name], importance="high", subject="機械の負荷が高い状態が続いています",
            body_md=body), timeout=3)
        if result.get("rejected") is True:
            claim.replace(rejected)
            logging.warning("Machine saturation Mail was rejected for %s", name)
            continue
        if not result.get("ok"):
            logging.warning("Machine saturation Mail failed or was unconfirmed")
        return


_MACHINE_RESOURCES = machine_resources.Monitor(
    _machine_agents, _PROCESS_API["process_start"], _machine_owner_absent, _worktree_root,
)


def _wsl_agent_command_matches(pid: int, name: str, program: str) -> bool:
    if program != "claude" or os.path.basename(name).lower() != "node":
        return True
    # The general Claude matcher is used for panes already associated with
    # Claude. Here we scan *all* panes, so check the npm entrypoint itself.
    try:
        proc = Path("/proc") / str(pid)
        argv = (proc / "cmdline").read_bytes().split(b"\0")
        if len(argv) < 3 or not argv[1]:
            return False
        script = Path(os.fsdecode(argv[1]))
        if not script.is_absolute():
            script = (proc / "cwd") / script
        return script.resolve().parts[-3:] == ("@anthropic-ai", "claude-code", "cli.js")
    except (OSError, RuntimeError, ValueError):
        return False


def _wsl_anchor_work() -> tuple[dict, list, bool]:
    """What keeps the distro running now (see dashboard/wsl_anchor.py).

    A live claude / codex / antigravity / dsh / hermes process in any pane of any tmux
    session except infra and warm-up pools. Only the process's exit ends it,
    so an agent waiting for approval or a reply keeps holding. The dashboard,
    Mail, the watcher and tmux control clients do not count. A recorder
    may stay attached even when nobody is viewing the session.
    Launch reservations and page leases are counted by the controller.
    Returns known=False when tmux or ps could not be read.
    """
    anchor = _wsl_anchor_module()
    fmt = SEP.join(["#{session_name}", "#{pane_pid}"])
    panes = _tmux_observed(["list-panes", "-a", "-F", fmt])
    if panes is None:
        return {}, [], False
    rows = [parts for parts in (_split_tmux_fields(line) for line in panes.splitlines())
            if len(parts) >= 2 and parts[0] not in INFRA_NAMES and parts[0] not in WARMUP_NAMES]
    if not rows:
        return {"agents": 0}, [], True
    tree = _process_tree_snapshot()
    if tree is None:
        return {}, [], False
    pids: list = []
    seen: set[int] = set()
    for parts in rows:
        for program in ("claude", "codex", "antigravity", *harness_runtime.HARNESSES):
            pid = _agent_process_pid(parts[1], tree, program, match=_wsl_agent_command_matches)
            if pid and pid not in seen:
                seen.add(pid)
                pids.append([pid, anchor.process_start_ticks(pid)])
                break
    return {"agents": len(pids)}, pids, True


def wsl_anchor_status() -> dict:
    """Header / doctor view. Only meaningful under WSL with the anchor on."""
    if not _is_wsl():
        return {"ok": True, "state": "unsupported"}
    anchor = _wsl_anchor_module()
    if not anchor.enabled():
        return {"ok": True, "state": "disabled"}
    controller = _WSL_ANCHOR["controller"]
    if controller is None:
        return {"ok": True, "state": "stopped"}
    status = anchor._read_json(anchor.state_dir() / "status.json")
    updated = float(status.get("updated") or 0)
    if not status or updated < controller.started_at:
        return {"ok": True, "state": "starting"}
    # The header must not keep showing an old "kept" when ticks stopped.
    age = max(0, round(time.time() - updated))
    status.pop("observed_at", None)  # Internal to launch reservation checks.
    return {"ok": True, **status, "age": age}


@contextlib.contextmanager
def _wsl_anchor_launch():
    """Hold WSL for a launch before it starts, until it settles.

    Reserve, then wait for the controller to establish a hold or report a
    failure. Yield the reservation token with the outcome so the caller can
    report a failed hold or pass a live reservation to an asynchronous launch.
    """
    controller = _WSL_ANCHOR["controller"]
    if controller is None:
        yield None
        return
    anchor = _wsl_anchor_module()
    token = f"spawn-{secrets.token_hex(6)}"
    since = time.time()
    try:
        anchor.reserve(controller.dir, token)
    except OSError as exc:
        yield (None, {}, {"state": "failed", "error": f"cannot reserve the WSL hold: {exc}"})
        return
    handed = {"on": False}
    try:
        controller.wake.set()
        status = controller.settled(since, anchor.READY_TIMEOUT_SECONDS + 15)
        yield (token, handed, status)
    finally:
        if not handed["on"]:
            anchor.release_reservation(controller.dir, token)


_WSL_ANCHOR_ASYNC: dict[str, str] = {}


def _wsl_anchor_settle(name: str) -> None:
    token = _WSL_ANCHOR_ASYNC.pop(name, None)
    controller = _WSL_ANCHOR["controller"]
    if token and controller is not None:
        _wsl_anchor_module().release_reservation(controller.dir, token)


def do_spawn_held(payload: dict) -> dict:
    """do_spawn, with WSL held from before the launch until it settles."""
    if payload.get("dry_run") is True:
        return do_spawn(payload)
    with _wsl_anchor_launch() as reservation:
        result = do_spawn(payload)
        if not reservation:
            return result
        token, handed, status = reservation
        state = (status or {}).get("state")
        if state in ("holding", "unknown", "releasing"):
            result["wsl_hold"] = {"ok": True, "state": state}
        else:
            # The launch still runs (a window may be open), but nothing is
            # known to keep WSL for it: say so instead of reporting success.
            result["wsl_hold"] = {
                "ok": False,
                "state": state or "timeout",
                "error": (status or {}).get("error") or "the WSL hold did not start in time",
                "hint": "keep an Ubuntu window open until this agent has finished",
            }
        name = str(result.get("child_name") or result.get("name") or "")
        if token and result.get("pending") and name:
            # An asynchronous launch settles later: _spawn_launch_record
            # releases the reservation then (or it expires).
            _WSL_ANCHOR_ASYNC[name] = token
            handed["on"] = True
            if _SPAWN_LAUNCHES.get(name, {}).get("state") not in (None, "launching"):
                _wsl_anchor_settle(name)
        return result


def wsl_anchor_page_lease(body: dict) -> dict:
    """A visible ORRERY page renews its lease; closing it drops the lease."""
    controller = _WSL_ANCHOR["controller"]
    if controller is None:
        return {"ok": True, "active": False}
    token = str(body.get("id") or "")
    ok = _wsl_anchor_module().touch_page_lease(controller.dir, f"page-{token}", bool(body.get("release")))
    if ok and not body.get("release"):
        controller.wake.set()
    return {"ok": ok, "active": True} if ok else {"ok": False, "error": "bad lease id"}


def _start_wsl_anchor() -> None:
    """Under WSL, hold the distro while agents work; let it stop afterwards."""
    if not _is_wsl():
        return
    anchor = _wsl_anchor_module()
    if not anchor.enabled():
        return
    distro = _wsl_distro()
    if not distro:
        print("wsl-anchor: not started: WSL_DISTRO_NAME is unset and wslpath could not determine the distro name",
              file=sys.stderr, flush=True)
        return
    directory = anchor.state_dir()
    script = os.path.join(HERE, "wsl_anchor.py")
    controller = anchor.Controller(
        _wsl_anchor_work,
        directory,
        distro,
        lambda nonce: [sys.executable, script, "hold", str(directory), nonce],
    )
    _WSL_ANCHOR["controller"] = controller
    threading.Thread(target=controller.run_forever, name="wsl-anchor", daemon=True).start()


JS_ERROR_LOG = os.path.join(HERE, "logs", "js-errors.log")


def _log_js_error(body: dict) -> dict:
    """Land a JS exception raised inside the UI, one JSON object per line.

    The dashboard is often viewed inside a webview with no devtools (ORRERY),
    where a thrown exception is invisible: it only shows up as "clicking that
    does nothing".  This gives such a failure somewhere to land, so a user can
    hand over one log line instead of a symptom.
    """
    try:
        os.makedirs(os.path.dirname(JS_ERROR_LOG), exist_ok=True)
        line = json.dumps(
            {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "where": str(body.get("where", ""))[:80],
                "msg": str(body.get("msg", ""))[:500],
                "src": str(body.get("src", ""))[:200],
                "line": body.get("line"),
                "col": body.get("col"),
                "stack": str(body.get("stack", ""))[:1500],
                "ua": str(body.get("ua", ""))[:120],
            },
            ensure_ascii=False,
        )
        with open(JS_ERROR_LOG, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}


class DashboardHTTPServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer's reverse DNS lookup runs between bind() and listen().
        # The dashboard only needs its bound address to serve requests.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, request, client_address):
        # Log client-side write disconnects in one line; keep full tracebacks elsewhere.
        _, exc, tb = sys.exc_info()
        if tb is not None and isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            while tb.tb_next is not None:
                tb = tb.tb_next
            code = tb.tb_frame.f_code
            if code.co_name == "write" and os.path.basename(code.co_filename) == "socketserver.py":
                print(f"[{type(self).__name__}] client disconnected: {type(exc).__name__}", file=sys.stderr, flush=True)
                return
        super().handle_error(request, client_address)


def main():
    legacy_http_admission.configured_origins(os.environ.get(legacy_http_admission.SETTING, ""))
    _start_supervisor_watchdog()
    _start_child_resume_maintenance()
    _start_wsl_anchor()
    _start_provider_stall_monitor()

    # The picker's Claude default checks the claude a child runs; find it once
    # here, where starting a login shell is allowed (requests may not).
    threading.Thread(target=_bind_claude_child_cli_path, args=(HOOKS_DIR,), daemon=True).start()
    srv = DashboardHTTPServer((BIND_HOST, PORT), Handler)
    machine_stop = threading.Event()
    if machine_resources.SUPPORTED:
        threading.Thread(target=_MACHINE_RESOURCES.run, name="machine-resources", daemon=True,
                         args=(machine_stop, _notify_machine_saturation, _clear_machine_saturation)).start()
    print(f"agent-dashboard listening on http://{BIND_HOST}:{PORT}/")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        machine_stop.set()
        _stop_provider_stall_monitor()
        _stop_turn_stall_monitor()


if __name__ == "__main__":
    main()
