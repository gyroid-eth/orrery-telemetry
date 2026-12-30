#!/usr/bin/env python3
"""Which tools a child agent is given: the ``base`` and ``tools`` selection.

A selection has two parts:

``base``
    ``"default"`` keeps the launch as it was before this option existed:
    a Claude child gets ORRERY Mail as its only configured MCP server, while
    Claude in Chrome follows the launch selection. On macOS the generated
    relay provides computer use. A Codex child inherits the user's unrelated
    MCP servers, with desktop and Chrome access
    requiring selection. ``"mail-only"`` promises that the child
    gets nothing beyond ORRERY Mail except what ``tools`` names.

``tools``
    ``browser`` (Claude in Chrome, optionally a deviceId), ``chrome_extension``
    (the bundled Chrome extension plugin in Codex), ``screen`` (
    computer use, ``read`` or ``operate``; the generated relay on macOS,
    or a named MCP server such as Windows-MCP), ``mcp``
    (user MCP servers chosen by name) and ``approve_all`` (servers in ``mcp``
    whose every tool is approved; the CLI form is ``mcp:<server>:all``).

Selecting anything (``mail-only`` or any tool) makes the launch fail closed:
if the selection cannot be applied exactly, the child is not started. This
is a policy for the child, not an isolation boundary: the child runs as the
same user and can edit its own configuration.

What a screen selection exposes and approves is decided by an allow list,
the classification table TOOL_TABLE: for a known server and version it lists
the tools that only read the screen (``read``), the tools that operate the
screen (``operate``: click, type, open windows), and every tool it publishes
(``all``). Tools in neither class (PowerShell, Registry, files, processes,
clipboard, ...) are not screen tools. ``screen:read`` exposes and approves
``read``; ``screen:operate`` exposes and approves ``read`` + ``operate``;
everything else is hidden (Claude ``--disallowed-tools``, Codex
``enabled_tools``). Only the separate ``mcp:<server>:all`` approves every
tool of a known version, including ones that run arbitrary code on the host.

Approval stays inside the child's own launch, never in the user's settings:
a headless child would otherwise stop at the first approval prompt (Claude,
measured on WSL 2026-10-01) or fail under ``never`` (Codex). Claude gets
``--allowed-tools`` and Codex ``approval_mode = "approve"``, tool by tool and
only for tools the table knows. A whole server is never approved: a server of
unknown version, or one selected with plain ``mcp:<server>``, is copied or
enabled, and its tools still need the user's own approval. Because approval
comes only from the table, a resume after the server was upgraded to a version
the table does not know approves nothing rather than more.

Usage (the launcher and the dashboard):
  child_tools.py parse --provider P [--base B] [--tools SPEC]... [--chrome 0|1] [--chrome-device D]
  child_tools.py check-personal-browser --spec JSON
  child_tools.py claude-plan --spec JSON --cwd DIR --chrome 0|1 [--claude-json PATH]
  child_tools.py claude-config --spec JSON --cwd DIR --out PATH --runner R --child NAME
      --project-key K --token-file T --mcp-url U --mail-env E --runtime-dir D
      --bearer-mode M [--python-bin P] [--parent-agent NAME] [--claude-json PATH]
  child_tools.py codex-record --spec JSON --out PATH
  child_tools.py prompt --spec JSON --provider P [--standalone 0|1]
  child_tools.py windows-session --spec JSON
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import shutil
import runpy
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager, suppress
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

BASES = ("default", "mail-only")
ACCESS = ("read", "operate")
BROWSER_MODES = ("off", "temporary", "personal", "ego")
BROWSER_AUTHS = ("public", "login")
TOOL_KINDS = ("browser", "browser_mode", "browser_profile", "browser_auth",
              "personal_browser", "browser_off", "chrome_extension", "screen", "screen_off", "mcp", "approve_all",
              "efficient_file_io", "claude_extras")
CLAUDE_EXTRAS = ("Workflow", "ScheduleWakeup", "ReportFindings", "ListAgents",
                 "Artifact", "ArtifactData", "ArtifactCheck", "ArtifactComments",
                 "mcp__claude-artifacts__get_artifact", "mcp__claude-artifacts__guide",
                 "mcp__claude-artifacts__list_artifacts", "mcp__claude-artifacts__publish_files",
                 "mcp__claude-artifacts__read_artifact")
# profiles() ids are short labels (e.g. "Profile 5"), never shell or prompt text.
PROFILE_ID_RE = re.compile(r"[^,\"'\\\x00-\x1f]{1,64}")
_EGO_CACHE: dict[tuple[str, str, bool], tuple[float, dict]] = {}
_EGO_WINDOWS_PATH = Path("/mnt/c/Program Files/Citro Labs/ego lite/Application/Current/ego-browser.exe")
_EGO_VERSION_BANNER = re.compile(r"ego-browser v?[0-9]+(?:\.[0-9]+)+(?:[-+][0-9A-Za-z.+-]+)?")
_WSL_INTEROP_ERROR = re.compile(r"(?im)^(?:<\d+>)?WSL .*ERROR: .*(?:interop|connect|socket)")
_EGO_ANCHOR: dict | None = None
_EGO_ANCHOR_LOCK = threading.Lock()


class ToolsError(ValueError):
    """The selection is invalid or cannot be applied as requested."""


@lru_cache(maxsize=1)
def _personal_browser_registry():
    path = Path(__file__).resolve().parents[1] / "dashboard" / "chrome_readiness.py"
    return runpy.run_path(str(path))


def valid_personal_browser(browser):
    return isinstance(browser, str) and browser in _personal_browser_registry()["PERSONAL_BROWSERS"]


def check_personal_browser(browser):
    """Repeat readiness before a managed launch or a recorded relaunch."""
    if not browser:
        return
    wsl = sys.platform == "linux" and running_in_wsl()
    if sys.platform != "darwin" and not wsl:
        raise ToolsError("My Browser is available on macOS and WSL2.")
    registry = _personal_browser_registry()
    if browser not in {choice["id"] for choice in registry["verified_browser_choices"](wsl=wsl)}:
        raise ToolsError("This My Browser choice has not been verified on this OS.")
    status = registry["personal_browser_status"](browser, wsl=wsl)
    if status["unavailable"]:
        raise ToolsError(status["reason"])


class EgoError(ToolsError):
    def __init__(self, state):
        self.state = state
        super().__init__(f"ego_{state}: {ego_reason(state)}")


def ego_on_wsl() -> bool:
    # The Dashboard service can lack WSL_DISTRO_NAME even if interop is off.
    return sys.platform == "linux" and (
        running_in_wsl() or "microsoft-standard" in os.uname().release.lower())


def ego_reason(state) -> str:
    return {
        "ready": "",
        "not_installed": ("ego-browser.exe is not installed or could not be found on Windows."
                          if ego_on_wsl() else "ego lite is not installed on this Mac."),
        "interop_unavailable": ("Windows interop is unavailable. Open a WSL terminal "
                                "from the Windows desktop and try again."),
        "not_running": "ego lite is installed but not answering. Open ego lite and try again.",
        "relay": "Restart WSL from a non-elevated Windows terminal or choose Browser Off.",
        "timeout": "ego lite timed out. Check that the app is running and try again.",
        "error": "ego lite did not answer its version check.",
        "platform_unsupported": "ego lite requires macOS or WSL2 with Windows interop.",
    }.get(state, "ego lite is unavailable.")


def ego_harness_reason(provider, *, legacy_new_spawn=True, sandbox=None, standalone=False,
                       managed_resume=False) -> str:
    """WSL support depends on the launch path, independently of app health."""
    if not ego_on_wsl():
        return ""
    provider = {"claude-code": "claude", "codex-cli": "codex",
                "gemini": "antigravity", "agy": "antigravity"}.get(provider, provider)
    if provider not in {"claude", "codex", "dsh", "hermes", "antigravity"}:
        return "ego lite on WSL2 requires a supported managed child launcher."
    if not (legacy_new_spawn or managed_resume):
        return "ego lite on WSL2 requires a managed launch."
    if sandbox is None:
        return ""
    if provider == "claude" and not standalone and sandbox != "off":
        return "ego lite on WSL2 is unavailable with the Claude child sandbox enabled."
    # Codex and dsh only need the interop socket that the launcher already
    # selected; their file/approval policy does not change the Windows shim.
    if provider == "hermes" and sandbox != "local":
        return "ego lite on WSL2 requires the managed local Hermes terminal backend."
    if provider == "antigravity" and sandbox != "off":
        return "ego lite on WSL2 requires the Antigravity terminal sandbox to be explicitly off."
    return ""


def _ego_wsl_anchor():
    # Works both from the checkout and the installed hooks directory, including
    # when this module is loaded by filename or the child uses another cwd.
    global _EGO_ANCHOR
    with _EGO_ANCHOR_LOCK:
        if _EGO_ANCHOR is None:
            path = Path(__file__).resolve().parents[1] / "dashboard" / "wsl_anchor.py"
            try:
                _EGO_ANCHOR = runpy.run_path(str(path), run_name="_agentstack_ego_wsl_anchor")
            except OSError as exc:
                raise EgoError("interop_unavailable") from exc
        return _EGO_ANCHOR


def _ego_interop_env(anchor):
    try:
        # ego lite drives the browser in the interactive desktop, so reject
        # Session 0 sockets (a service/SSH login) just like the screen relay.
        return anchor["interop_env"](interactive=True)
    except OSError as exc:
        raise EgoError("interop_unavailable") from exc


def _ego_windows_call(argv, *, timeout):
    anchor = _ego_wsl_anchor()
    for _ in range(2):
        env = _ego_interop_env(anchor)
        socket = env["WSL_INTEROP"]
        identity = _interop_id(socket) if argv[1:3] == ["nodejs", "-e"] else None
        try:
            result = subprocess.run(argv, env=env, cwd="/", stdin=subprocess.DEVNULL,
                                    capture_output=True, encoding="utf-8", errors="replace",
                                    timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise EgoError("timeout") from exc
        except OSError as exc:
            if not Path(argv[0]).is_file():
                raise EgoError("not_installed") from exc
        else:
            if identity and result.returncode == 10:
                result.ego_origin = (socket, identity)
            if not result.returncode or not (
                    _WSL_INTEROP_ERROR.search(result.stderr or "") or not os.path.exists(socket)):
                return result
        anchor["invalidate_interop"](socket)
    raise EgoError("interop_unavailable")


def _windows_registry_value(key, name) -> str:
    reg = _ego_wsl_anchor()["_windows_system_program"]("reg.exe")
    if reg:
        try:
            result = _ego_windows_call([reg, "query", key, "/v", name], timeout=2)
        except EgoError as exc:
            # A missing/unresponsive registry helper doesn't make interop or
            # the independently discovered binary unusable.
            if exc.state == "interop_unavailable":
                raise
        else:
            if result.returncode == 0:
                for line in result.stdout.splitlines():
                    fields = line.strip().split(None, 2)
                    if len(fields) == 3 and fields[0].casefold() == name.casefold() and fields[1].startswith("REG_"):
                        return fields[2]
    return ""


_WINDOWS_LINUX_PATH_CACHE = {}
_WINDOWS_LINUX_PATH_LOCK = threading.Lock()


def _windows_linux_path(value) -> Path | None:
    """One wslpath call per distinct Windows path for this process.

    Only a successful absolute path is remembered: a transient failure must
    be retried on the next probe instead of surviving until a restart.
    """
    if not value:
        return None
    key = str(value)
    with _WINDOWS_LINUX_PATH_LOCK:
        cached = _WINDOWS_LINUX_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    try:
        result = subprocess.run(["wslpath", "-u", value], stdin=subprocess.DEVNULL,
                                capture_output=True, encoding="utf-8", errors="replace", timeout=1)
    except (OSError, subprocess.SubprocessError):
        return None
    path = Path(result.stdout.strip())
    if result.returncode != 0 or not path.is_absolute():
        return None
    with _WINDOWS_LINUX_PATH_LOCK:
        if len(_WINDOWS_LINUX_PATH_CACHE) >= 128:
            _WINDOWS_LINUX_PATH_CACHE.clear()
        _WINDOWS_LINUX_PATH_CACHE[key] = path
    return path


def _ego_windows_candidates():
    for name in ("ego-browser", "ego-browser.exe"):
        if found := shutil.which(name):
            yield Path(found)
    profile = _windows_linux_path(os.environ.get("USERPROFILE"))
    relative = Path(".local/share/ego/active_version_dir/ego-browser.exe")
    if profile:
        yield profile / relative
    yield _EGO_WINDOWS_PATH
    if not profile:
        profile = _windows_linux_path(_windows_registry_value(r"HKCU\Volatile Environment", "USERPROFILE"))
        if profile:
            yield profile / relative
    for entry in _windows_registry_value(r"HKCU\Environment", "Path").split(";"):
        entry = entry.strip().strip('"')
        prefix = "%userprofile%"
        if entry.casefold().startswith(prefix) and profile:
            directory = profile / entry[len(prefix):].lstrip("\\/").replace("\\", "/")
        else:
            directory = _windows_linux_path(entry)
        if directory:
            yield directory / "ego-browser.exe"


def _ego_windows_executable(candidate) -> str:
    try:
        path = candidate.resolve(strict=True)
        if path.suffix.lower() != ".exe" or not path.is_file() or not os.access(path, os.X_OK):
            return ""
        with path.open("rb") as handle:
            header = handle.read(64)
            if len(header) != 64 or header[:2] != b"MZ":
                return ""
            handle.seek(int.from_bytes(header[60:64], "little"))
            return str(path) if handle.read(4) == b"PE\0\0" else ""
    except (OSError, RuntimeError):
        return ""


def _ego_candidates(home=None):
    base = Path(home).expanduser() if home else Path.home()
    yield base / ".local" / "bin" / "ego-browser"
    found = shutil.which("ego-browser")
    if found:
        yield Path(found)


def ego_binary(home=None) -> str:
    """Find the native CLI, or an executable PE on WSL. May raise on interop failure."""
    if ego_on_wsl():
        _ego_interop_env(_ego_wsl_anchor())
        for candidate in _ego_windows_candidates():
            if binary := _ego_windows_executable(candidate):
                return binary
        return ""
    for candidate in _ego_candidates(home):
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return ""


def ego_state(home=None, *, refresh: bool = False) -> dict:
    """{state, version, binary}; platform-gated and cached for 30 seconds."""
    wsl = ego_on_wsl()
    key = (str(home or ""), sys.platform, wsl)
    now = time.monotonic()
    hit = _EGO_CACHE.get(key)
    if hit and not refresh and now - hit[0] < 30:
        return dict(hit[1])
    binary = ""
    try:
        binary = _require_ego_binary(home)
        result = _ego_call(binary, ["--version"], timeout=1)
        lines = _ego_output_lines(result)
        if wsl:
            lines = (line for line in lines if _EGO_VERSION_BANNER.fullmatch(line))
        version = next(lines, "")
        state = {"state": "ready" if not result.returncode and (version or not wsl) else "error",
                 "version": version, "binary": binary}
    except EgoError as exc:
        state = {"state": exc.state, "version": "", "binary": binary}
    _EGO_CACHE[key] = (now, state)
    return dict(state)


def _require_ego_binary(home=None) -> str:
    if sys.platform != "darwin" and not ego_on_wsl():
        raise EgoError("platform_unsupported")
    binary = ego_binary(home)
    if not binary:
        raise EgoError("not_installed")
    return binary


def _ego_call(binary, args, *, timeout):
    if ego_on_wsl():
        return _ego_windows_call([binary, *args], timeout=timeout)
    try:
        return subprocess.run([binary, *args], stdin=subprocess.DEVNULL, capture_output=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise EgoError("timeout") from exc
    except (OSError, subprocess.SubprocessError) as exc:
        raise EgoError("not_running" if args[0] == "nodejs" else "error") from exc


def _ego_output_lines(result, *, reverse=False):
    for stream in (result.stdout, result.stderr):
        lines = (stream or "").replace("\r", "").splitlines()
        for line in reversed(lines) if reverse else lines:
            if line.strip():
                yield line.strip()


def browser_profiles(home=None, *, timeout: float = 3.0, strict=False) -> list[dict]:
    """Live profiles() results. Display polling may treat probe failures as empty."""
    try:
        return _ego_profiles(_require_ego_binary(home), timeout=timeout)
    except EgoError:
        if strict:
            raise
        return []


_INTEROP_DIR = "/run/WSL"
_INTEROP_SCAN_LIMIT = 64
_INTEROP_TRY_LIMIT = 4


def _interop_socket(fd, name):
    if not re.fullmatch(r"[0-9]+_interop", name):
        return None
    try:
        info = os.lstat(name, dir_fd=fd)
        directory = os.fstat(fd)
    except OSError:
        return None
    # In a user namespace the WSL service owner can be unmapped.
    if stat.S_ISSOCK(info.st_mode) and info.st_uid == directory.st_uid and not directory.st_mode & 0o022:
        return info.st_mtime_ns, (info.st_dev, info.st_ino, info.st_ctime_ns)


def _interop_id(path):
    directory, name = os.path.split(path)
    if directory != _INTEROP_DIR:
        return None
    with suppress(OSError):
        fd = os.open(directory, _EGO_DIRECTORY_FLAGS)
        try:
            if found := _interop_socket(fd, name):
                return found[1]
        finally:
            os.close(fd)


def _alternate_sockets(origin, deadline):
    """Bound even the directory walk, without changing normal WSL selection."""
    candidates = []
    with suppress(OSError):
        fd = os.open(_INTEROP_DIR, _EGO_DIRECTORY_FLAGS)
        try:
            with os.scandir(fd) as entries:
                for _ in range(_INTEROP_SCAN_LIMIT):
                    if time.monotonic() >= deadline:
                        return []
                    entry = next(entries, None)
                    if entry is None:
                        break
                    found = _interop_socket(fd, entry.name)
                    if found and found[1] != origin:
                        candidates.append((found[0], os.path.join(_INTEROP_DIR, entry.name), found[1]))
        finally:
            os.close(fd)
    return sorted(candidates, reverse=True)[:_INTEROP_TRY_LIMIT]


def _alternate_profiles(binary, script, origin, deadline):
    """Retry only the fixed read, never a browser command supplied by the caller."""
    anchor = _ego_wsl_anchor()
    powershell = anchor["_powershell"]()
    if not powershell or not origin:
        raise EgoError("relay")

    def probe(path, identity, args):
        left = deadline - time.monotonic()
        if left <= 0 or not identity or _interop_id(path) != identity:
            return None
        try:
            reply = subprocess.run(args, env=dict(os.environ, WSL_INTEROP=path), cwd="/",
                                   stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                   errors="replace", timeout=min(left, 1.5))
        except (OSError, subprocess.TimeoutExpired):
            return None
        if not reply.returncode and _interop_id(path) == identity:
            return reply

    def desktop(path, identity):
        reply = probe(path, identity, [powershell, "-NoProfile", "-NonInteractive", "-Command",
                      "[Security.Principal.WindowsIdentity]::GetCurrent().User.Value; "
                      "[System.Diagnostics.Process]::GetCurrentProcess().SessionId"])
        fields = reply.stdout.split() if reply else []
        if (len(fields) == 2 and re.fullmatch(r"S-1-[0-9-]+", fields[0])
                and re.fullmatch(r"[1-9][0-9]*", fields[1])):
            return fields

    owner = desktop(*origin)
    if owner:
        for _, path, identity in _alternate_sockets(origin[1], deadline):
            if time.monotonic() >= deadline or _interop_id(origin[0]) != origin[1]:
                break
            if identity == origin[1] or desktop(path, identity) != owner:
                continue
            result = probe(path, identity, [binary, "nodejs", "-e", script])
            if result:
                return result, json.dumps([path, *identity], separators=(",", ":"))
    raise EgoError("relay")


class _EgoProfiles(list):
    # Process-local metadata for shim creation, never part of the JSON rows.
    route = None


def _ego_profiles(binary, *, timeout=3.0) -> list[dict]:
    script = ('const list = await profiles(); console.log(JSON.stringify((list || []).map(p => '
              '({id: p.id ?? p.profileId, name: p.name ?? p.displayName ?? p.label}))));')
    deadline = time.monotonic() + timeout
    result = _ego_call(binary, ["nodejs", "-e", script], timeout=timeout)
    profiles = _EgoProfiles()
    if (ego_on_wsl() and result.returncode == 10 and "medium-integrity relay failed" in (result.stderr or "")
            and "cannot enable SE_IMPERSONATE" in result.stderr and "(0x514)" in result.stderr):
        result, profiles.route = _alternate_profiles(binary, script, getattr(result, "ego_origin", None), deadline)
    if result.returncode:
        raise EgoError("not_running")
    for line in _ego_output_lines(result, reverse=True):
        try:
            rows = json.loads(line)
        except ValueError:
            continue
        if isinstance(rows, list):
            break
    else:
        raise EgoError("not_running")
    for row in rows:
        if not isinstance(row, dict):
            continue
        profile_id, name = row.get("id"), row.get("name")
        if not isinstance(profile_id, str) or not PROFILE_ID_RE.fullmatch(profile_id):
            continue
        profiles.append({"id": profile_id,
                         "name": name if isinstance(name, str) and name else profile_id})
    return profiles


def check_ego_launch(spec, *, provider, sandbox, standalone=False, managed_resume=False, shim_args=None):
    """Resolve the verified Windows binary and current profile for this launch."""
    tools = spec["tools"]
    if tools.get("browser_mode") != "ego" or not ego_on_wsl():
        return ""
    if reason := ego_harness_reason(provider, sandbox=sandbox, standalone=standalone,
                                    legacy_new_spawn=not managed_resume, managed_resume=managed_resume):
        raise ToolsError(reason)
    binary = _require_ego_binary()
    profile = tools.get("browser_profile")
    profiles = _ego_profiles(binary) if profile else []
    if not profile or profile not in {row["id"] for row in profiles}:
        raise ToolsError("ego_profile_missing: the selected profile is no longer in ego lite")
    if shim_args is not None and getattr(profiles, "route", None):
        shim_args.extend(["ego-exec-bound", profiles.route])
    return binary


class EgoShim(NamedTuple):
    path: str
    device: int
    inode: int
    file_device: int | None = None
    file_inode: int | None = None


_EGO_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_EGO_NAME_EVENTS = 0x40 | 0x80 | 0x100 | 0x200  # IN_MOVED_FROM, IN_MOVED_TO, IN_CREATE, IN_DELETE


@contextmanager
def _watch_ego_creation(parent_fd):
    """Detect a name replacement before the first open on Linux, where mkdir returns no FD."""
    if os.uname().sysname != "Linux":
        yield None
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    watch_fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    if watch_fd < 0:
        raise ToolsError("ego_shim_path: could not watch shim creation")
    try:
        path = os.fsencode(f"/proc/self/fd/{parent_fd}")
        if libc.inotify_add_watch(watch_fd, path, _EGO_NAME_EVENTS) < 0:
            raise ToolsError("ego_shim_path: could not watch the shim parent")
        yield watch_fd
    finally:
        os.close(watch_fd)


def _check_ego_creation_events(watch_fd, name):
    if watch_fd is None:
        return
    import struct
    header = struct.Struct("iIII")  # inotify_event: wd, mask, cookie, len
    expected = os.fsencode(name)
    events = []
    while True:
        try:
            data = os.read(watch_fd, 65536)
        except BlockingIOError:
            break
        offset = 0
        while offset < len(data):
            _watch, mask, _cookie, length = header.unpack_from(data, offset)
            offset += header.size
            if mask & (0x4000 | 0x8000):  # IN_Q_OVERFLOW, IN_IGNORED
                raise ToolsError("ego_shim_path: shim creation could not be verified")
            if data[offset:offset + length].rstrip(b"\0") == expected:
                events.append(mask & _EGO_NAME_EVENTS)
            offset += length
    if events != [0x100]:  # IN_CREATE
        raise ToolsError("ego_shim_path: the shim directory was replaced during creation")


@contextmanager
def _ego_shim_parent(parent, *, create=False):
    """Walk and create directories without following any component symlink."""
    if not parent.is_absolute() or '..' in parent.parts:
        raise ToolsError("ego_shim_path: the runtime path must be canonical")
    fd = os.open(parent.anchor, _EGO_DIRECTORY_FLAGS)
    try:
        for part in parent.parts[1:]:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, dir_fd=fd)
            try:
                next_fd = os.open(part, _EGO_DIRECTORY_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                raise
            except OSError as exc:
                raise ToolsError("ego_shim_path: the runtime path must contain only real directories") from exc
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def _check_ego_shim_dir(parent_fd, name, shim_fd, shim):
    try:
        current = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
    except FileNotFoundError as exc:
        raise ToolsError("ego_shim_path: the shim directory was replaced") from exc
    opened = os.fstat(shim_fd)
    if (not stat.S_ISDIR(current.st_mode) or (current.st_dev, current.st_ino) != (shim.device, shim.inode)
            or not os.path.samestat(current, opened)):
        raise ToolsError("ego_shim_path: the shim directory was replaced")


def _check_ego_shim_file(shim_fd, shim):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    identity = shim.file_device, shim.file_inode
    try:
        expected = os.stat("ego-browser", dir_fd=shim_fd, follow_symlinks=False)
        if not stat.S_ISREG(expected.st_mode) or (expected.st_dev, expected.st_ino) != identity:
            raise ToolsError("ego_shim_path: the shim executable was replaced")
        handle = os.open("ego-browser", flags, dir_fd=shim_fd)
        try:
            opened = os.fstat(handle)
            current = os.stat("ego-browser", dir_fd=shim_fd, follow_symlinks=False)
        finally:
            os.close(handle)
    except OSError as exc:
        raise ToolsError("ego_shim_path: the shim executable was replaced") from exc
    if (not stat.S_ISREG(current.st_mode) or (opened.st_dev, opened.st_ino) != identity
            or not os.path.samestat(current, opened)):
        raise ToolsError("ego_shim_path: the shim executable was replaced")


def _remove_ego_shim(parent_fd, name, shim_fd, shim):
    _check_ego_shim_dir(parent_fd, name, shim_fd, shim)
    if shim.file_inode is not None:
        _check_ego_shim_file(shim_fd, shim)
        _check_ego_shim_dir(parent_fd, name, shim_fd, shim)
        os.unlink("ego-browser", dir_fd=shim_fd)
    _check_ego_shim_dir(parent_fd, name, shim_fd, shim)
    os.rmdir(name, dir_fd=parent_fd)


def prepare_ego_shim(spec, runtime, *, provider, sandbox, standalone=False, managed_resume=False) -> EgoShim | None:
    """Prepare a private shim after verifying the effective launch policy."""
    shim_args = []
    binary = check_ego_launch(spec, provider=provider, sandbox=sandbox, standalone=standalone,
                              managed_resume=managed_resume, shim_args=shim_args)
    if not binary:
        return None
    parent = Path(runtime).absolute() / "child-agents"
    if os.pathsep in str(parent):
        raise ToolsError("The ego lite shim directory contains a PATH separator.")
    with _ego_shim_parent(parent, create=True) as fd:
        name = "ego-browser-" + uuid.uuid4().hex
        shim = None
        shim_fd = None
        try:
            with _watch_ego_creation(fd) as watch_fd:
                os.mkdir(name, 0o700, dir_fd=fd)
                try:
                    shim_fd = os.open(name, _EGO_DIRECTORY_FLAGS, dir_fd=fd)
                except OSError as exc:
                    raise ToolsError("ego_shim_path: the shim directory was replaced") from exc
                _check_ego_creation_events(watch_fd, name)
            created = os.fstat(shim_fd)
            if (created.st_uid != os.getuid() or not stat.S_ISDIR(created.st_mode)
                    or stat.S_IMODE(created.st_mode) != 0o700 or os.listdir(shim_fd)):
                raise ToolsError("ego_shim_path: the new shim directory must be private and empty")
            shim = EgoShim(str(parent / name), created.st_dev, created.st_ino)
            _check_ego_shim_dir(fd, name, shim_fd, shim)
            command = shlex.join([sys.executable, "-B", str(Path(__file__).resolve()),
                                  *(shim_args or ["ego-exec"]), binary])
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            handle = os.open("ego-browser", flags, 0o700, dir_fd=shim_fd)
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                executable = os.fstat(stream.fileno())
                shim = shim._replace(file_device=executable.st_dev, file_inode=executable.st_ino)
                _check_ego_shim_dir(fd, name, shim_fd, shim)
                stream.write(f'#!/bin/sh\nexec {command} "$@"\n')
                os.fchmod(stream.fileno(), 0o700)
            if parent.resolve(strict=True) != parent or not os.path.samestat(parent.stat(), os.fstat(fd)):
                raise ToolsError("ego_shim_path: the runtime directory changed while preparing the shim")
            _check_ego_shim_file(shim_fd, shim)
            _check_ego_shim_dir(fd, name, shim_fd, shim)
        except BaseException:
            if shim is not None:
                with suppress(OSError, ToolsError):
                    _remove_ego_shim(fd, name, shim_fd, shim)
            raise
        finally:
            if shim_fd is not None:
                os.close(shim_fd)
        return shim


def needs_windows_interop(spec):
    tools = (spec or {}).get("tools", {})
    return (tools.get("browser_mode") in {"ego", "personal"} or "browser" in tools
            or bool(tools.get("chrome_extension")) or bool(tools.get("screen"))
            or SCREEN_SERVER in tools.get("mcp", ()))


def _path_without_ego_shim(path, inherited):
    normalized = os.path.normpath(inherited)
    original = None
    with suppress(OSError):
        original = os.stat(inherited)
    kept = []
    for part in path.split(os.pathsep):
        if os.path.normpath(part) == normalized:
            continue
        if original is not None:
            with suppress(OSError):
                if os.path.samestat(os.stat(part or "."), original):
                    continue
        kept.append(part)
    return os.pathsep.join(kept)


def ego_launch_environment(env, shim=None, *, keep_interop=False):
    """Strip an inherited child's shim before installing the current child's own."""
    env = dict(env)
    inherited = env.pop("AGENTSTACK_EGO_SHIM_DIR", "")
    if inherited:
        env["PATH"] = _path_without_ego_shim(env.get("PATH", ""), inherited)
    if not (shim or keep_interop):
        env.pop("WSL_INTEROP", None)
    if shim:
        verify_ego_shim(shim)
        env["AGENTSTACK_EGO_SHIM_DIR"] = shim.path
        env["PATH"] = shim.path + os.pathsep + env.get("PATH", os.defpath)
    return env


def ego_shell_environment(spec=None, *, keep_interop=False):
    # The login shell starts after tmux supplies its global environment.
    helper = shlex.quote(str(Path(__file__).with_name("ego_launch_environment.sh").resolve()))
    bin_dir = shlex.quote(str(Path(__file__).resolve().parents[1] / "bin"))
    mode = " interop" if keep_interop or needs_windows_interop(spec) else ""
    # Put the installed commands in front of the pane's own PATH. The ego
    # prefix runs later and prepends its shim, so the shim stays first.
    return f'export PATH={bin_dir}:"$PATH"; . {helper} && ags_ego_launch_environment{mode} || exit 1; '


@contextmanager
def _open_ego_shim(shim):
    path = Path(shim.path)
    if path.parent.name != "child-agents" or not re.fullmatch(r"ego-browser-[0-9a-f]{32}", path.name):
        raise ToolsError("ego_shim_path: invalid shim directory")
    with _ego_shim_parent(path.parent) as parent_fd:
        try:
            shim_fd = os.open(path.name, _EGO_DIRECTORY_FLAGS, dir_fd=parent_fd)
        except FileNotFoundError:
            raise
        except OSError as exc:
            raise ToolsError("ego_shim_path: the shim directory was replaced") from exc
        try:
            yield parent_fd, path.name, shim_fd
        finally:
            os.close(shim_fd)


def verify_ego_shim(shim):
    with _open_ego_shim(shim) as (parent_fd, name, shim_fd):
        _check_ego_shim_dir(parent_fd, name, shim_fd, shim)
        _check_ego_shim_file(shim_fd, shim)
        _check_ego_shim_dir(parent_fd, name, shim_fd, shim)


def discard_ego_shim(shim):
    if shim is not None:
        with suppress(FileNotFoundError), _open_ego_shim(shim) as (parent_fd, name, shim_fd):
            _remove_ego_shim(parent_fd, name, shim_fd, shim)


def ego_shell_prefix(spec, runtime, *, provider, sandbox, standalone=False, managed_resume=False):
    """Check the launch now and create the shim only inside the owned pane."""
    if not check_ego_launch(spec, provider=provider, sandbox=sandbox, standalone=standalone,
                            managed_resume=managed_resume):
        return ""
    helper = [sys.executable, "-B", str(Path(__file__).resolve())]
    command = [*helper, "ego-prepare", "--receipt",
               "--spec", json.dumps(spec, separators=(",", ":")), "--runtime-dir", str(runtime),
               "--provider", provider, "--sandbox", sandbox]
    if standalone:
        command.append("--standalone")
    if managed_resume:
        command.append("--managed-resume")
    return (
        f'_ags_ego_receipt=$({shlex.join(command)}) && [ -n "$_ags_ego_receipt" ] || exit 1; '
        '_ags_ego_dir=${_ags_ego_receipt#* }; '
        f'_ags_ego_cleanup() {{ {shlex.join(helper)} ego-discard --receipt "$_ags_ego_receipt" '
        '>/dev/null 2>&1 || :; }; trap _ags_ego_cleanup EXIT; '
        f'{shlex.join(helper)} ego-verify --receipt "$_ags_ego_receipt" || exit 1; '
        'export AGENTSTACK_EGO_SHIM_DIR="$_ags_ego_dir" PATH="$_ags_ego_dir:$PATH"; '
    )


def _exec_ego_shim(binary, args, route=None):
    if not _ego_windows_executable(Path(binary)):
        raise EgoError("not_installed")
    if route is not None:
        try:
            path, dev, ino, stamp = json.loads(route)
            if _interop_id(path) == (dev, ino, stamp):
                os.execve(binary, [binary, *args], dict(os.environ, WSL_INTEROP=path))
        except (TypeError, ValueError, OSError):
            pass
        raise EgoError("relay")
    anchor = _ego_wsl_anchor()
    for _ in range(2):
        env = _ego_interop_env(anchor)
        try:
            os.execve(binary, [binary, *args], env)
        except OSError:
            anchor["invalidate_interop"](env["WSL_INTEROP"])
    raise EgoError("interop_unavailable")


CODEX_CHROME_PLUGIN = "chrome@openai-bundled"
CODEX_NATIVE_CUA_PLUGIN = "unified-computer-use@openai-bundled"
SERVER_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
DEVICE_RE = re.compile(r"[A-Za-z0-9._:-]{1,128}")
# Claude Code's built-in computer use server (macOS only). It is enabled per
# project with /mcp, which records it in ~/.claude.json projects[<dir>].
BUILTIN_SCREEN = "computer-use"
CODEX_RECORD_VERSION = 1
MAX_RECORD_BYTES = 4096

# The classification table. Each entry lists the tools of one server version
# that only read the screen, those that operate the screen, and every tool it
# publishes. A tool in neither class is not a screen tool and is approved only
# by an explicit mcp:<server>:all. Source for Windows-MCP 0.8.6:
# src/windows_mcp/tools/*.py at tag v0.8.6 (CursorTouch/Windows-MCP), 20 tools;
# not screen: Clipboard, FileSystem, Notification, PowerShell, Process,
# Registry, Scrape.
TOOL_TABLE: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {
    "windows-mcp": {
        "0.8.6": {
            "read": ("Screenshot", "Snapshot"),
            "operate": (
                "App", "Click", "DisplayInventory", "Move", "MultiEdit",
                "MultiSelect", "Scroll", "Shortcut", "Type", "Wait", "WaitFor",
            ),
            "all": (
                "App", "Click", "Clipboard", "DisplayInventory", "FileSystem",
                "Move", "MultiEdit", "MultiSelect", "Notification", "PowerShell",
                "Process", "Registry", "Scrape", "Screenshot", "Scroll",
                "Shortcut", "Snapshot", "Type", "Wait", "WaitFor",
            ),
        },
    },
}
# Browser MCP: chrome-devtools-mcp. Source: the tools/list of 1.10.1 (30
# tools, read with an MCP initialize + tools/list on 2026-10-05). Generated
# definitions use that version. A user configuration with an unlisted version
# or without a pin is classified by tool NAME
# (the "*" entry): only the names below are exposed and approved, one by one,
# and a tool a newer version adds is neither exposed nor approved. "all" is
# listed only for a pinned version, so ``mcp:<server>:all`` still needs one.
# Browser / operate explicitly approves all known names, including arbitrary
# page JS (evaluate_script and navigate_page.initScript), host file output and
# upload. Read excludes every tool with a host output-path argument: approval
# cannot distinguish its arguments.
_CHROME_DEVTOOLS_READ = (
    "get_console_message", "get_css_styles",
    "list_console_messages", "list_network_requests", "list_pages",
    "performance_analyze_insight", "select_page", "wait_for",
)
_CHROME_DEVTOOLS_OPERATE = (
    "click", "close_page", "drag", "emulate", "fill", "fill_form",
    "handle_dialog", "hover", "navigate_page", "new_page", "press_key",
    "resize_page", "type_text",
    "evaluate_script", "upload_file", "take_heapsnapshot",
    "performance_start_trace", "performance_stop_trace", "lighthouse_audit",
    "get_network_request", "take_screenshot", "take_snapshot",
)
CHROME_DEVTOOLS_VERSION = "1.10.1"
TOOL_TABLE["chrome-devtools-mcp"] = {
    "*": {"read": _CHROME_DEVTOOLS_READ, "operate": _CHROME_DEVTOOLS_OPERATE},
    CHROME_DEVTOOLS_VERSION: {
        "read": _CHROME_DEVTOOLS_READ,
        "operate": _CHROME_DEVTOOLS_OPERATE,
        "all": tuple(sorted(_CHROME_DEVTOOLS_READ + _CHROME_DEVTOOLS_OPERATE)),
    },
}
# Packages whose unpinned or unlisted-version definition is classified by name.
NAME_CLASSIFIED = ("chrome-devtools-mcp",)
# Claude in Chrome: 22 tool names observed in Claude Code 2.1.289 on
# 2026-10-05. Checked against that version's bundled tool definitions.
# Approve by name for this launch only; new tools are not approved implicitly.
CLAUDE_CHROME_TOOLS = (
    "browser_batch", "computer", "file_upload", "find", "form_input",
    "get_page_text", "gif_creator", "javascript_tool", "list_connected_browsers",
    "navigate", "read_console_messages", "read_network_requests", "read_page",
    "resize_window", "select_browser", "shortcuts_execute", "shortcuts_list",
    "switch_browser", "tabs_close_mcp", "tabs_context_mcp", "tabs_create_mcp",
    "upload_image",
)
_PACKAGE_VERSION_RE = re.compile(
    r"(?:^|[/\\\s])([A-Za-z0-9_.-]+?)(?:@|==)(\d+(?:\.\d+){1,3})$")


SCREEN_SERVER = "orrery-screen"


@lru_cache(maxsize=1)
def _screen_state():
    return runpy.run_path(str(Path(__file__).with_name("screen_state.py")))


def _screen_tools(platform: str | None = None) -> tuple[str, ...]:
    state = _screen_state()
    resolver = state.get("tools_for_platform")
    if callable(resolver):
        return tuple(resolver(platform))
    return tuple(state["TOOLS"])


def screen_mode(spec: dict) -> str | None:
    tools = spec["tools"]
    screen = tools.get("screen") or {}
    if screen.get("server") == SCREEN_SERVER:
        return "view" if screen["access"] == "read" else "control"
    return "off" if SCREEN_SERVER in tools.get("mcp", ()) else None


def check_screen_relay(spec, *, allow_cached=False):
    """Validate the interpreter for a managed relay without creating a binding.

    The default checks on every call.  Only a read-only display path passes
    ``allow_cached=True``; a launch or permission change must stay fresh.
    """
    if screen_mode(spec) is not None:
        try:
            _screen_state()["_python"](os.environ.get("AGENTSTACK_MAIL_ENV"),
                                       allow_cached=allow_cached)
        except (OSError, ValueError) as exc:
            raise ToolsError("The Computer use relay Python is unavailable") from exc


def screen_definition(spec, runtime, project, child, generation, *, allow_cached=False, **options):
    mode = screen_mode(spec)
    if not generation:
        if mode is not None:
            raise ToolsError("orrery-screen requires a bound child launch generation")
        return None
    state = _screen_state()
    try:
        return state["definition"](runtime, project, child, generation, mode,
                                   allow_cached=allow_cached, **options)
    except (OSError, ValueError) as exc:
        raise ToolsError(str(exc)) from exc


def _cua_server(name: str, definition=None) -> bool:
    def normalized(value):
        return re.sub(r"[^a-z0-9]", "", value.lower())
    if normalized(name) in ("cuadriver", "cuarelay", "cuadriverwsl", "orreryscreen"):
        return True
    if not isinstance(definition, dict):
        return False
    args = definition.get("args", ())
    for word in (definition.get("command"), *(args if isinstance(args, list) else ())):
        if isinstance(word, str) and re.search(
                r"(?<![a-z0-9_-])cua[-_](?:driver(?:-wsl)?|relay)(?![a-z0-9_-])", word.lower()):
            return True
    return False


def _check_screen_source(spec, name, definition, *, platform=None):
    if name == SCREEN_SERVER:
        return
    if (platform or sys.platform) == "darwin" and (
            _cua_server(name, definition) or _native_desktop_server(name, definition)):
        raise ToolsError("Use orrery-screen for Computer use on macOS")
    if screen_mode(spec) is not None and _cua_server(name, definition):
        raise ToolsError("orrery-screen cannot be combined with a direct Cua Driver server")


def _gui_node_repl(definition: dict) -> bool:
    command = definition.get("command")
    if not isinstance(command, str) or Path(command).name not in {"node_repl", "node_repl.exe"}:
        return False
    env = definition.get("env")
    return "cua_node" in Path(command).parts or (isinstance(env, dict) and any(
        key in env for key in ("SKY_CUA_SERVICE_PATH", "NODE_REPL_INSTRUCTIONS_USE_CASE_COMPUTER_USE")))


def _native_desktop_server(name: str, definition: dict) -> bool:
    return name in (BUILTIN_SCREEN, "cua_repl") or _gui_node_repl(definition)


def looks_like_agent_mail(name: str) -> bool:
    normalized = name.replace("-", "").replace("_", "").replace('"', "").lower()
    return normalized in {"agentmail", "mcpagentmail", "agentstackmail", "orrerymail"}


def _server_name(value: Any, what: str) -> str:
    if not isinstance(value, str) or not SERVER_RE.fullmatch(value):
        raise ToolsError(f"{what} must match [A-Za-z0-9_-]{{1,64}}")
    if looks_like_agent_mail(value):
        raise ToolsError(
            f"{what} {value!r} is ORRERY Mail; the child always gets its own "
            "authenticated Mail, so do not select it")
    return value


# --------------------------------------------------------------------------- #
# the selection
# --------------------------------------------------------------------------- #
def normalize_selection(base: Any = None, tools: Any = None) -> dict:
    """Validate and canonicalize the selection independent of launch policy."""
    if base is None:
        base = "default"
    if base not in BASES:
        raise ToolsError("base must be \"default\" or \"mail-only\"")
    if tools is None:
        tools = {}
    if not isinstance(tools, dict):
        raise ToolsError("tools must be an object")
    unknown = sorted(set(tools) - set(TOOL_KINDS))
    if unknown:
        raise ToolsError(f"unknown tools: {', '.join(unknown)}")
    result: dict[str, Any] = {}
    for key in ("efficient_file_io", "claude_extras"):
        if key in tools:
            if type(tools[key]) is not bool:
                raise ToolsError(f"tools.{key} must be a boolean")
            result[key] = tools[key]
    if "browser_mode" in tools:
        mode = tools["browser_mode"]
        if mode not in BROWSER_MODES or any(key in tools for key in ("browser", "browser_off", "chrome_extension")):
            raise ToolsError("Select one Browser mode")
        result["browser_mode"] = mode

    mode = tools.get("browser_mode")
    if "personal_browser" in tools:
        if mode != "personal" or not valid_personal_browser(tools["personal_browser"]):
            raise ToolsError("personal_browser requires browser_mode personal and an ID of chrome, brave or edge")
        result["personal_browser"] = tools["personal_browser"]
    if mode == "ego" and "browser_profile" not in tools and "browser_auth" not in tools:
        raise ToolsError("ego lite needs a profile id or a sign-in choice")
    if "browser_profile" in tools:
        if mode != "ego":
            raise ToolsError("browser_profile requires browser_mode ego")
        profile = tools["browser_profile"]
        if not isinstance(profile, str) or not PROFILE_ID_RE.fullmatch(profile):
            raise ToolsError("browser_profile must be one profile id (1-64 chars, no spaces, commas or quotes)")
        result["browser_profile"] = profile
    if "browser_auth" in tools:
        if mode != "ego":
            raise ToolsError("browser_auth requires browser_mode ego")
        auth = tools["browser_auth"]
        if auth not in BROWSER_AUTHS:
            raise ToolsError("browser_auth must be \"public\" or \"login\"")
        result["browser_auth"] = auth

    if "browser" in tools:
        browser = tools["browser"]
        if browser is True:
            browser = {}
        if not isinstance(browser, dict) or set(browser) - {"device"}:
            raise ToolsError("tools.browser must be true or {\"device\": \"<deviceId>\"}")
        device = browser.get("device", "")
        if not isinstance(device, str):
            raise ToolsError("tools.browser.device must be a string")
        device = device.strip()
        if device and not DEVICE_RE.fullmatch(device):
            raise ToolsError("tools.browser.device must match [A-Za-z0-9._:-]{1,128}")
        result["browser"] = {"device": device}

    if "chrome_extension" in tools:
        if tools["chrome_extension"] is not True:
            raise ToolsError("tools.chrome_extension must be true")
        result["chrome_extension"] = True

    if "browser_off" in tools:
        if tools["browser_off"] is not True:
            raise ToolsError("tools.browser_off must be true")
        if "browser" in tools or "chrome_extension" in tools:
            raise ToolsError("Browser Off cannot be combined with a browser selection")
        result["browser_off"] = True

    if "screen_off" in tools:
        if tools["screen_off"] is not True:
            raise ToolsError("tools.screen_off must be true")
        if "screen" in tools:
            raise ToolsError("Computer use Off cannot be combined with a screen selection")
        result["screen_off"] = True

    if "screen" in tools:
        screen = tools["screen"]
        if isinstance(screen, str):
            screen = {"access": screen}
        if not isinstance(screen, dict) or set(screen) - {"access", "server"}:
            raise ToolsError(
                "tools.screen must be \"read\", \"operate\" or "
                "{\"access\": ..., \"server\": \"<name>\"}")
        access = screen.get("access")
        if access not in ACCESS:
            raise ToolsError("tools.screen.access must be \"read\" or \"operate\"")
        server = screen.get("server")
        if server is not None:
            server = _server_name(server, "tools.screen.server")
        result["screen"] = {"access": access, "server": server}

    if "mcp" in tools:
        names = tools["mcp"]
        if not isinstance(names, list) or not names:
            raise ToolsError("tools.mcp must be a non-empty list of server names")
        checked = [_server_name(name, "tools.mcp entry") for name in names]
        if len(set(checked)) != len(checked):
            raise ToolsError("tools.mcp lists a server twice")
        if (result.get("browser_off") or "browser_mode" in result) and "chrome-devtools" in checked:
            raise ToolsError("A Browser mode cannot be combined with an explicit chrome-devtools MCP")
        if result.get("screen_off") and any(_cua_server(name) for name in checked):
            raise ToolsError("Computer use Off cannot be combined with an explicit screen MCP")
        screen_server = (result.get("screen") or {}).get("server")
        if screen_server in checked:
            raise ToolsError(
                f"{screen_server!r} is already selected as the screen server; "
                "list it only once")
        result["mcp"] = sorted(checked)

    if "approve_all" in tools:
        names = tools["approve_all"]
        if not isinstance(names, list) or not names:
            raise ToolsError("tools.approve_all must be a non-empty list of server names")
        checked = [_server_name(name, "tools.approve_all entry") for name in names]
        if len(set(checked)) != len(checked) or not set(checked) <= set(result.get("mcp", ())):
            raise ToolsError(
                "each tools.approve_all server must be listed once and also in tools.mcp")
        if SCREEN_SERVER in checked:
            raise ToolsError("orrery-screen already has a fixed per-tool approval list")
        result["approve_all"] = sorted(checked)
    return {"base": base, "tools": result}


def normalize(base: Any = None, tools: Any = None, *, platform: str | None = None) -> dict:
    """Validate a launch selection and use the managed relay for macOS Cua."""
    spec = normalize_selection(base, tools)
    result = spec["tools"]
    if platform is None:
        platform = sys.platform
    if platform == "darwin":
        screen = result.get("screen")
        names = result.get("mcp", [])
        direct = {name for name in names if name != SCREEN_SERVER and _cua_server(name)}
        if screen and (screen["server"] is None or _cua_server(screen["server"])):
            screen["server"] = SCREEN_SERVER
        if direct:
            if screen and screen["server"] != SCREEN_SERVER:
                raise ToolsError("Select one screen server")
            result.setdefault("screen", {"access": "operate", "server": SCREEN_SERVER})
        if SCREEN_SERVER == result.get("screen", {}).get("server"):
            direct.add(SCREEN_SERVER)
        for key in ("mcp", "approve_all"):
            if key in result:
                remaining = [name for name in result[key] if name not in direct]
                if remaining:
                    result[key] = remaining
                else:
                    result.pop(key)
    return spec


def parse_cli(values: list[str]) -> dict:
    """Turn /delegate --tools values into a ``tools`` object.

    Accepted forms (comma separated or repeated): ``browser``,
    ``browser:<deviceId>``, ``chrome-extension``, ``no-screen``, ``screen`` (= operate), ``screen:read``,
    ``screen:operate``, ``screen:<read|operate>:<server>``, ``mcp:<server>``
    and ``mcp:<server>:all`` (also approve every tool of that server)."""
    tools: dict[str, Any] = {}
    for value in values:
        for item in (part.strip() for part in value.split(",")):
            if not item:
                raise ToolsError("empty --tools entry")
            kind, _, rest = item.partition(":")
            if kind == "browser":
                if "browser" in tools:
                    raise ToolsError("--tools browser given twice")
                tools["browser"] = {"device": rest}
            elif item == "claude-extras":
                if "claude_extras" in tools:
                    raise ToolsError("--tools claude-extras given twice")
                tools["claude_extras"] = True
            elif kind == "efficient-file-io" and rest in ("on", "off"):
                if "efficient_file_io" in tools:
                    raise ToolsError("Select one efficient-file-io setting")
                tools["efficient_file_io"] = rest == "on"
            elif kind == "browser-mode" and rest in BROWSER_MODES:
                if "browser_mode" in tools:
                    raise ToolsError("Select one Browser mode")
                tools["browser_mode"] = rest
            elif kind == "browser-personal":
                if "personal_browser" in tools:
                    raise ToolsError("--tools browser-personal given twice")
                tools["personal_browser"] = rest
            elif kind == "browser-profile":
                if not rest or not PROFILE_ID_RE.fullmatch(rest):
                    raise ToolsError("--tools browser-profile needs one profile id")
                if "browser_profile" in tools:
                    raise ToolsError("--tools browser-profile given twice")
                tools["browser_profile"] = rest
            elif kind == "browser-auth" and rest in BROWSER_AUTHS:
                if "browser_auth" in tools:
                    raise ToolsError("--tools browser-auth given twice")
                tools["browser_auth"] = rest
            elif item == "no-browser":
                tools["browser_off"] = True
            elif item == "chrome-extension":
                if "chrome_extension" in tools:
                    raise ToolsError("--tools chrome-extension given twice")
                tools["chrome_extension"] = True
            elif item == "no-screen":
                tools["screen_off"] = True
            elif kind == "screen":
                if "screen" in tools:
                    raise ToolsError("--tools screen given twice")
                access, _, server = rest.partition(":")
                screen: dict[str, Any] = {"access": access or "operate"}
                if server:
                    screen["server"] = server
                tools["screen"] = screen
            elif kind == "mcp":
                name, _, approve = rest.partition(":")
                if not name:
                    raise ToolsError("--tools mcp needs a server name: mcp:<name>")
                if approve not in ("", "all"):
                    raise ToolsError("--tools mcp:<name> takes only :all after the name")
                tools.setdefault("mcp", []).append(name)
                if approve:
                    tools.setdefault("approve_all", []).append(name)
            else:
                raise ToolsError(
                    f"unknown --tools entry {item!r} (browser[:deviceId], no-browser, chrome-extension, "
                    "no-screen, screen[:read|:operate[:server]], mcp:<server>[:all])")
    return tools


def restrictive(spec: dict) -> bool:
    """True when the launch must fail closed."""
    return spec["base"] == "mail-only" or bool(spec["tools"].keys() - {"efficient_file_io", "claude_extras"})


def check_provider(spec: dict, provider: str) -> None:
    tools = spec["tools"]
    if "claude_extras" in tools and provider != "claude":
        raise ToolsError("claude-extras is available only for Claude children")
    if tools.get("browser_mode") == "ego" and (reason := ego_harness_reason(provider)):
        raise ToolsError(reason)
    if "chrome_extension" in tools:
        if provider != "codex":
            raise ToolsError("chrome-extension is available only for Codex children")
        if sys.platform != "darwin" and screen_mode(spec) is not None:
            raise ToolsError("chrome-extension cannot be combined with orrery-screen")
    if provider == "codex":
        browser = tools.get("browser")
        if browser is not None and browser["device"]:
            raise ToolsError(
                "a deviceId selects a Claude in Chrome browser; a Codex child "
                "uses the user's chrome-devtools MCP server, so give plain "
                "\"browser\" without a deviceId")
        screen = tools.get("screen")
        if screen and screen["server"] is None:
            raise ToolsError(
                "a Codex child has no built-in screen tool; name the user's "
                "screen server (screen:<read|operate>:<server>)")
    elif provider in ("dsh", "hermes"):
        return
    elif provider in ("gemini", "antigravity", "agy") and sys.platform in {"darwin", "linux"}:
        names = tools.get("mcp", [])
        screen = tools.get("screen")
        if (spec["base"] != "default" or set(tools) - {"screen", "screen_off", "mcp", "browser_mode", "browser_profile", "browser_auth", "personal_browser", "efficient_file_io"}
                or (screen and screen["server"] != SCREEN_SERVER)
                or any(name != SCREEN_SERVER for name in names)):
            raise ToolsError("Antigravity supports only the managed Computer use selection")
        if sys.platform == "linux" and not running_in_wsl() and screen_mode(spec) is not None:
            raise ToolsError("Computer use requires Windows Cua Driver when running Antigravity on Linux")
    elif provider != "claude":
        if restrictive(spec) or "efficient_file_io" in tools:
            raise ToolsError(f"base and tools are not supported for provider: {provider}")


def merge_chrome(spec: dict, chrome: bool, device: str, *, provider="claude") -> tuple[bool, str]:
    """Combine the older claude_chrome fields with tools.browser.

    Both may be given only when they agree on the deviceId."""
    browser = spec["tools"].get("browser")
    mode = spec["tools"].get("browser_mode")
    if "personal_browser" in spec["tools"]:
        if chrome or device:
            raise ToolsError("My Browser cannot be combined with Claude in Chrome or a device ID")
        return False, ""
    if mode == "ego" and (chrome or device):
        raise ToolsError("ego lite cannot be combined with Claude in Chrome")
    if (spec["tools"].get("browser_off") or mode in ("off", "temporary")) and (chrome or device):
        raise ToolsError("Browser Off cannot be combined with Claude in Chrome")
    if mode == "personal" and provider == "claude":
        return True, device
    if browser is None:
        return chrome, device
    if chrome and device and browser["device"] and device != browser["device"]:
        raise ToolsError(
            "claude_chrome_device and tools.browser.device name different browsers")
    return True, browser["device"] or device


def _direct_chrome_package(definition: dict) -> str | None:
    """Recognize a direct npx package invocation, never an incidental argument.

    Only launcher flags that do not change the executed package are accepted.
    In particular, --package/-p and -c may run an entirely different program.
    """
    command = definition.get("command")
    args = definition.get("args") or []
    if not isinstance(command, str) or not isinstance(args, list):
        return None
    launcher = re.split(r"[/\\]", command)[-1]
    if (launcher == "node.exe" and args and isinstance(args[0], str)
            and args[0].lower().replace("\\", "/").endswith("/node_modules/npm/bin/npx-cli.js")):
        args = args[1:]
    elif launcher not in ("npx", "npx.cmd", "npx.exe"):
        return None
    options = True
    for word in args:
        if options and word == "--":
            options = False
            continue
        if options and word in ("-y", "--yes", "--no"):
            continue
        if not isinstance(word, str):
            return None
        if re.fullmatch(r"chrome-devtools-mcp(?:@[A-Za-z0-9_.-]+)?", word):
            return word
        return None
    return None


def table_entry(definition: dict) -> tuple[str, str, dict] | None:
    """The classification-table entry for a server definition, if known.

    The package and version are read from the command line (``pkg@1.2.3`` or
    ``pkg==1.2.3``, e.g. ``uvx windows-mcp@0.8.6``). A wrapper script or an
    unpinned package is not in the table, except for a direct npx invocation
    of chrome-devtools-mcp, classified by name. An incidental dependency
    (``uvx --with pkg@1.2.3 other``) is not the executed server."""
    chrome_package = _direct_chrome_package(definition)
    if chrome_package is not None:
        package = "chrome-devtools-mcp"
        version = chrome_package.partition("@")[2]
        versions = TOOL_TABLE[package]
        version = version if version in versions else "*"
        return package, version, versions[version]
    words = [definition.get("command")] + list(definition.get("args") or [])
    for index, word in enumerate(words):
        if not isinstance(word, str):
            continue
        if index > 0 and words[index - 1] in ("--with", "-w"):
            continue
        match = _PACKAGE_VERSION_RE.search(word.strip())
        if not match:
            continue
        package, version = match.group(1).lower(), match.group(2)
        if package in NAME_CLASSIFIED:
            continue
        entry = TOOL_TABLE.get(package, {}).get(version)
        if entry is not None:
            return package, version, entry
    return None


def _describe(spec: dict, provider: str = "claude") -> list[str]:
    tools = spec["tools"]
    parts = []
    browser = tools.get("browser")
    if browser is not None:
        parts.append("browser (Claude in Chrome"
                     + (f", deviceId {browser['device']})" if browser["device"] else ")")
                     if provider != "codex" else "browser (the chrome-devtools MCP server)")
    if "chrome_extension" in tools:
        parts.append("Chrome extension plugin")
    if tools.get("browser_mode") == "ego":
        parts.append("ego lite browser")
    if personal := tools.get("personal_browser"):
        label = _personal_browser_registry()["PERSONAL_BROWSERS"][personal][0]
        parts.append(f"My Browser ({label}, chrome-devtools MCP)")
    screen = tools.get("screen")
    if screen is not None:
        where = f"MCP server {screen['server']}" if screen["server"] else "computer use"
        parts.append(f"computer use, {screen['access']} ({where})")
    approve_all = set(tools.get("approve_all", ()))
    for name in tools.get("mcp", ()):
        parts.append(f"MCP server {name}"
                     + (" (every tool approved)" if name in approve_all else ""))
    return parts


def _approval(spec: dict, name: str, definition: dict,
              browser_server: str | None = None) -> tuple[list[str], list[str]]:
    """(tools to expose and approve, tools to hide) for one selected server.

    Empty lists mean: copy/enable the server, approve nothing, hide nothing."""
    tools = spec["tools"]
    screen = tools.get("screen")
    if name == browser_server and (screen is None or screen["server"] != name):
        # A Codex child's browser: the user's browser MCP server, operated.
        screen = {"access": "operate", "server": name}
    entry = table_entry(definition)
    if name in tools.get("approve_all", ()):
        if entry is None or "all" not in entry[2]:
            raise ToolsError(
                f"MCP server {name!r} is not a server version in the classification table, so ORRERY "
                "cannot list its tools to approve them all (mcp:<name>:all); select "
                "it without :all and approve its tools in your own settings")
        return list(entry[2]["all"]), []
    if screen is None or screen["server"] != name:
        return [], []
    if entry is None:
        if screen["access"] == "read":
            raise ToolsError(
                f"MCP server {name!r} is not a server version in the classification table (the "
                "command line must pin it, e.g. windows-mcp@0.8.6), so it cannot be "
                "given read only; screen:operate gives it with no tool approved")
        return [], []
    table = entry[2]
    exposed = list(table["read"])
    if screen["access"] == "operate":
        exposed += list(table["operate"])
    return exposed, [tool for tool in table.get("all", ()) if tool not in exposed]


# --------------------------------------------------------------------------- #
# Claude
# --------------------------------------------------------------------------- #
def _load_claude_settings(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as handle:
            settings = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ToolsError(f"cannot read {path}: {exc}") from exc
    return settings if isinstance(settings, dict) else {}


def _project_entry(settings: dict, cwd: str) -> dict:
    projects = settings.get("projects")
    if not isinstance(projects, dict):
        return {}
    for key in dict.fromkeys((cwd, os.path.abspath(cwd), os.path.realpath(cwd))):
        entry = projects.get(key)
        if isinstance(entry, dict):
            return entry
    return {}


def _copyable_definition(name: str, settings: dict, cwd: str) -> dict:
    """The user's definition of one server, checked so a copy works and holds no secret."""
    project = _project_entry(settings, cwd).get("mcpServers")
    user = settings.get("mcpServers")
    definition = None
    for scope in (project, user):
        if isinstance(scope, dict) and name in scope:
            definition = scope[name]
            break
    if definition is None:
        raise ToolsError(
            f"MCP server {name!r} is not in ~/.claude.json (user scope or the "
            "project of the child's directory). Add it under mcpServers there, "
            "or choose Off to restart without it; see docs/computer-use.md. "
            "Servers from a project .mcp.json, a plugin or claude.ai connectors "
            "cannot be given to a child")
    if not isinstance(definition, dict):
        raise ToolsError(f"MCP server {name!r} has an invalid definition")
    for field in ("env", "headers"):
        if definition.get(field):
            raise ToolsError(
                f"MCP server {name!r} has {field} values; copying them would put "
                "credentials in the child's config, so it cannot be selected")
    kind = definition.get("type", "stdio")
    if kind == "stdio":
        command = definition.get("command")
        if not isinstance(command, str) or not os.path.isabs(command):
            raise ToolsError(
                f"MCP server {name!r} has a command that is not an absolute path "
                f"({command!r}); it would depend on the child's PATH and directory")
        cwd_field = definition.get("cwd")
        if cwd_field is not None and (not isinstance(cwd_field, str)
                                      or not os.path.isabs(cwd_field)):
            raise ToolsError(f"MCP server {name!r} has a relative cwd")
    elif not isinstance(definition.get("url"), str):
        raise ToolsError(f"MCP server {name!r} has no url")
    return dict(definition)


def claude_native_screen_flags(platform=None) -> list[str]:
    if (platform or sys.platform) != "darwin":
        return []
    deny = json.dumps({"deniedMcpServers": [{"serverName": BUILTIN_SCREEN}]}, separators=(",", ":"))
    return ["--settings", deny, "--disallowed-tools", f"mcp__{BUILTIN_SCREEN}"]


def claude_child_web_settings(cwd, *, config_dir=None) -> dict:
    """Keep even domain-specific ask/deny rules out of blanket tool grants."""
    home = Path(config_dir or os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    directory = Path(cwd).resolve()
    roots = [home]
    for parent in (directory, *directory.parents):
        roots.append(parent / ".claude")
        if (parent / ".git").exists() or parent == Path.home():
            break
    grants = ["WebSearch", "WebFetch"]
    for root in dict.fromkeys(roots):
        for filename in ("settings.json", "settings.local.json"):
            try:
                permissions = _load_claude_settings(str(root / filename)).get("permissions", {})
            except ToolsError:
                return {}
            if not isinstance(permissions, dict):
                return {}
            for key in ("deny", "ask"):
                rules = permissions.get(key, [])
                if not isinstance(rules, list) or not all(isinstance(rule, str) for rule in rules):
                    return {}
                blocked = {rule.partition("(")[0].strip() for rule in rules}
                grants = [tool for tool in grants if tool not in blocked and "*" not in blocked]
    return {"permissions": {"allow": grants}} if grants else {}


def claude_sandbox_flags(flags: list[str], *, sandbox: bool, cwd: str) -> list[str]:
    settings = {"sandbox": {"enabled": sandbox}}
    settings.update(claude_child_web_settings(cwd))
    if "--settings" not in flags:
        return [*flags, "--settings", json.dumps(settings, separators=(",", ":"))]
    index = flags.index("--settings") + 1
    settings = {**json.loads(flags[index]), **settings}
    return [*flags[:index], json.dumps(settings, separators=(",", ":")), *flags[index + 1:]]


def claude_child_flags(flags: list[str], spec: dict, *, sandbox: bool, cwd: str) -> list[str]:
    """Apply the same delegated-only policy on launch and resume."""
    flags = claude_sandbox_flags(flags, sandbox=sandbox, cwd=cwd)
    if spec.get("tools", {}).get("claude_extras") is not True:
        if "--disallowed-tools" in flags:
            flags[flags.index("--disallowed-tools") + 1] += "," + ",".join(CLAUDE_EXTRAS)
        else:
            flags += ["--disallowed-tools", ",".join(CLAUDE_EXTRAS)]
    return flags


def claude_chrome_allowed_tools() -> list[str]:
    """Known Claude in Chrome tools approved only for a Chrome launch."""
    return [f"mcp__claude-in-chrome__{tool}" for tool in CLAUDE_CHROME_TOOLS]


def claude_plan(spec: dict, *, cwd: str, chrome: bool, claude_json: str,
                platform: str | None = None, managed_screen: dict | None = None,
                legacy_ego_spawn=False, managed_resume=False, read_settings=None) -> dict:
    """What a Claude child is launched with: extra servers and CLI flags.

    Raises ToolsError whenever the selection cannot be honoured."""
    platform = platform or sys.platform
    spec = normalize(spec["base"], spec["tools"], platform=platform)
    tools = spec["tools"]
    mode = tools.get("browser_mode")
    personal = tools.get("personal_browser")
    if mode == "ego" and (reason := ego_harness_reason(
            "claude", legacy_new_spawn=legacy_ego_spawn, managed_resume=managed_resume)):
        raise ToolsError(reason)
    if personal:
        chrome, _ = merge_chrome(spec, chrome, "")
    else:
        chrome = chrome or "browser" in tools or mode == "personal"
    mail_only = spec["base"] == "mail-only"
    settings = (read_settings or _load_claude_settings)(claude_json)
    servers: dict[str, dict] = {}
    flags: list[str] = []
    allowed: list[str] = claude_chrome_allowed_tools() if chrome else []
    disallowed: list[str] = []

    screen = tools.get("screen")
    if screen and screen["server"] is None:
        raise ToolsError("The built-in computer use exists only on macOS; on this OS name "
                         "the screen server: screen:<read|operate>:<server>")

    extra_settings = {}
    if platform == "darwin":
        extra_settings["deniedMcpServers"] = [{"serverName": BUILTIN_SCREEN}]
        disallowed.append(f"mcp__{BUILTIN_SCREEN}")
    # The app installs a global skill that tells every agent to prefer ego.
    # Children that did not choose ego must not see it; a Claude child that did
    # keeps it as its browser skill.
    claude_home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    if mode != "ego" and any((root / "skills" / "ego-browser").is_dir()
                             for root in (claude_home, Path(claude_json).parent)):
        extra_settings["skillOverrides"] = {"ego-browser": "off"}
    if extra_settings:
        flags += ["--settings", json.dumps(extra_settings, separators=(",", ":"))]
    names = list(tools.get("mcp", ()))
    if screen is not None and screen["server"] is not None:
        names.append(screen["server"])
    for name in names:
        if name == SCREEN_SERVER:
            if managed_screen is not None:
                servers[name] = managed_screen
            continue
        definition = _copyable_definition(name, settings, cwd)
        if _codex_chrome_server(name, definition):
            definition = _with_windows_interop(definition)
        servers[name] = definition
        if mode and _codex_chrome_server(name, servers[name]):
            raise ToolsError("Select one browser server")
        _check_screen_source(spec, name, servers[name], platform=platform)

    for name in names:
        if name == SCREEN_SERVER:
            allowed += [f"mcp__{name}__{tool}" for tool in _screen_tools(platform)]
            continue
        if screen is not None and screen["server"] == name:
            entry = table_entry(servers[name])
            if entry is not None and entry[0] in NAME_CLASSIFIED and entry[1] == "*":
                raise ToolsError(
                    f"MCP server {name!r} must pin a version in the classification "
                    "table for Claude screen selection (e.g. chrome-devtools-mcp@1.10.1); "
                    "Claude cannot hide unknown tools with a name allowlist")
        exposed, hidden = _approval(spec, name, servers[name])
        allowed += [f"mcp__{name}__{tool}" for tool in exposed]
        disallowed += [f"mcp__{name}__{tool}" for tool in hidden]

    if mode == "temporary" or personal:
        name, definition = browser_mcp_for_tools(tools)
        if name in servers:
            raise ToolsError("Select one browser server")
        servers[name] = definition
    if (mail_only or personal or tools.get("browser_off") or mode in ("off", "temporary", "ego")) and not chrome:
        flags.append("--no-chrome")
    if allowed:
        flags += ["--allowed-tools", ",".join(allowed)]
    if disallowed:
        flags += ["--disallowed-tools", ",".join(disallowed)]
    return {"servers": servers, "flags": flags}


def _windows_interop_environment() -> dict:
    """The interactive WSL socket a Windows executable needs from a child.

    A dashboard started by systemd inherits no usable WSL_INTEROP (or one for
    Session 0), so Windows node.exe exits with ``Invalid argument`` before the
    MCP handshake. The screen relay already selects the user's desktop session
    the same way and passes that socket to its own Windows process.
    """
    try:
        socket = _ego_wsl_anchor()["interop_env"](interactive=True).get("WSL_INTEROP")
    except OSError as error:
        raise ToolsError(
            "Windows interop is unavailable for My Browser. Open a WSL terminal "
            "from the Windows desktop and try again.") from error
    if not socket:
        raise ToolsError(
            "Windows interop is unavailable for My Browser. Open a WSL terminal "
            "from the Windows desktop and try again.")
    return {"WSL_INTEROP": socket}


def _with_windows_interop(definition: dict) -> dict:
    """Give a Windows MCP executable the WSL desktop's interop socket."""
    command = definition.get("command")
    if (sys.platform != "linux" or not ego_on_wsl()
            or not isinstance(command, str) or not command.lower().endswith(".exe")):
        return definition
    env = dict(definition.get("env") or {})
    env.update(_windows_interop_environment())
    return {**definition, "env": env}


def _native_codex_browser(config: dict, *, explicit: bool = False) -> tuple[str, dict] | None:
    """Copy the Codex browser transport without discarding tool restrictions.

    Default inheritance carries the user's stdio definition, including env and
    PATH-based commands, just as a Codex child does. Claude's copy rules remain
    separate. Native clients cannot represent Codex tool filters or approvals.
    """
    servers = config.get('mcp_servers') or {}
    if not isinstance(servers, dict):
        raise ToolsError('native_mcp_selection_unsupported: invalid Codex servers')
    candidates = {name: value for name, value in servers.items()
                  if isinstance(value, dict) and (explicit or value.get('enabled') is not False)
                  and (name == 'chrome-devtools'
                       or (table_entry(value) or ('',))[0] in NAME_CLASSIFIED)}
    if not candidates:
        return None
    name = codex_browser_server(candidates)
    definition = candidates[name]
    # Do not drop enabled_tools/disabled_tools/tools or server-wide approval
    # settings: that would silently change the inherited permission scope.
    if set(definition) - {'command', 'args', 'env', 'cwd', 'enabled'}:
        raise ToolsError('native_mcp_selection_unsupported: Codex browser settings')
    if (not isinstance(definition.get('command'), str) or not definition['command']
            or not isinstance(definition.get('args', []), list)
            or any(not isinstance(arg, str) for arg in definition.get('args', []))
            or not isinstance(definition.get('env', {}), dict)
            or any(not isinstance(key, str) or not isinstance(value, str)
                   for key, value in definition.get('env', {}).items())
            or ('cwd' in definition and not isinstance(definition['cwd'], str))
            or ('enabled' in definition and not isinstance(definition['enabled'], bool))):
        raise ToolsError('native_mcp_selection_unsupported: invalid Codex browser transport')
    return name, _with_windows_interop(
        copy.deepcopy({key: value for key, value in definition.items() if key != 'enabled'}))


def _personal_chrome(definition):
    args = definition.get("args", ())
    return (isinstance(args, list) and any(arg in ("--autoConnect", "--auto-connect", "--autoConnect=true",
                                                  "--auto-connect=true") for arg in args)
            and "false" not in args
            and not any(arg.split("=", 1)[0] in ("--isolated", "--userDataDir", "--user-data-dir",
                "--browserUrl", "--browser-url", "--wsEndpoint", "--ws-endpoint", "--config", "-u", "-w")
                        for arg in args if isinstance(arg, str)))


def _browser_npx(home=None):
    command = shutil.which("npx")
    if command and (sys.platform != "linux" or not running_in_wsl() or shutil.which("node")):
        return {"command": command}
    # A user service can have a much shorter PATH than the login shell.
    home = home or Path.home()
    nvm = Path(os.environ.get("NVM_DIR") or home / ".nvm").expanduser()
    versions = nvm / "versions" / "node"
    installed = [folder for folder in versions.glob("v*") if re.fullmatch(r"v\d+\.\d+\.\d+", folder.name)]
    installed.sort(key=lambda folder: tuple(map(int, folder.name[1:].split("."))), reverse=True)
    managed_node = Path(os.environ.get("AGENTSTACK_DSH_NODE", ""))
    directories = [home / ".local/bin", home / ".nodebrew/current/bin", *(folder / "bin" for folder in installed)]
    if managed_node.is_absolute() and managed_node.is_file() and os.access(managed_node, os.X_OK):
        directories.insert(0, managed_node.parent)
    for directory in directories:
        if not all(path.is_file() and os.access(path, os.X_OK) for path in (directory / "npx", directory / "node")):
            continue
        # npx's env-based shebang must find Node beside the selected executable.
        path = os.pathsep.join(filter(None, (str(directory), os.environ.get("PATH", os.defpath))))
        return {"command": str(directory / "npx"), "env": {"PATH": path}}
    raise ToolsError("Install Node.js to use Chrome DevTools")


def _windows_browser_npx():
    """Use Windows Node so autoConnect discovers the Windows Chrome profile."""
    commands = [shutil.which("node.exe"), "/mnt/c/Program Files/nodejs/node.exe", "/c/Program Files/nodejs/node.exe"]
    for command in filter(None, commands):
        node = Path(command)
        script = node.with_name("node_modules") / "npm/bin/npx-cli.js"
        if not node.is_absolute() or not node.is_file() or not os.access(node, os.X_OK) or not script.is_file():
            continue
        try:
            windows_path = subprocess.check_output(["wslpath", "-w", str(script)], text=True, timeout=2).strip()
        except (OSError, subprocess.SubprocessError):
            break
        if re.fullmatch(r"[A-Za-z]:\\[^\x00-\x1f]+", windows_path):
            return {"command": str(node), "args": [windows_path]}
    raise ToolsError("My Browser requires Windows Node.js with npm when running in WSL")


_MAC_APPLICATIONS = Path("/Applications")
_TEMPORARY_BROWSER_SETTING = "AGENTSTACK_TEMPORARY_BROWSER_EXECUTABLE"
_TEMPORARY_BROWSERS = (
    ("Chrome", "Google Chrome", ("google-chrome-stable", "google-chrome")),
    ("Chromium", "Chromium", ("chromium", "chromium-browser")),
    ("Brave", "Brave Browser", ("brave-browser", "brave-browser-stable", "brave")),
    ("Edge", "Microsoft Edge", ("microsoft-edge-stable", "microsoft-edge")),
    ("Vivaldi", "Vivaldi", ("vivaldi-stable", "vivaldi")),
)


class TemporaryBrowser(NamedTuple):
    name: str | None = None
    executable: str | None = None
    override_reason: str = ""


def _mac_browser_executable(app, home):
    for directory in (_MAC_APPLICATIONS, home / "Applications"):
        path = directory / f"{app}.app" / "Contents/MacOS" / app
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


@lru_cache(maxsize=1)
def _installed_env_reader():
    return runpy.run_path(str(Path(__file__).with_name("installed-env.py")))


def _temporary_browser_override(home, wsl):
    configured = os.environ.get(_TEMPORARY_BROWSER_SETTING)
    if configured is None:
        install_home = Path(os.environ.get("AGENTSTACK_HOME") or home / ".agentstack").expanduser()
        reader = _installed_env_reader()
        try:
            _, configured = reader["read_assignment"](install_home / "env.sh", _TEMPORARY_BROWSER_SETTING)
        except reader["InvalidAssignment"]:
            return TemporaryBrowser(override_reason=f"{_TEMPORARY_BROWSER_SETTING} is not a valid setting.")
    if not configured:
        return TemporaryBrowser()
    path = Path(configured)
    if not path.is_absolute():
        reason = "must be an absolute path"
    else:
        try:
            executable = path.is_file() and os.access(path, os.X_OK)
        except (OSError, ValueError):
            executable = False
        if not executable:
            reason = "does not point to an executable file"
        elif wsl and (path.suffix.lower() == ".exe" or path.resolve().suffix.lower() == ".exe"):
            reason = "must point to an executable inside WSL"
        else:
            basename = path.name if path.name.isprintable() and path.name.strip() else None
            name = next((name for name, app, commands in _TEMPORARY_BROWSERS
                         if basename == app or basename in commands), basename)
            return TemporaryBrowser(name, configured)
    return TemporaryBrowser(override_reason=f"{_TEMPORARY_BROWSER_SETTING} {reason}.")


def temporary_browser_selection(home=None):
    """Resolve the executable and the catalog label for the same isolated launch."""
    if sys.platform not in ("darwin", "linux"):
        return TemporaryBrowser()
    home = home or Path.home()
    wsl = sys.platform == "linux" and running_in_wsl()
    override = _temporary_browser_override(home, wsl)
    if override.executable:
        return override
    for name, app, commands in _TEMPORARY_BROWSERS:
        if sys.platform == "darwin":
            if command := _mac_browser_executable(app, home):
                # DevTools MCP's stable Chrome lookup only checks /Applications.
                if name == "Chrome" and Path(command).is_relative_to(_MAC_APPLICATIONS):
                    command = None
                return TemporaryBrowser(name, command, override.override_reason)
        else:
            for alias in commands:
                if command := shutil.which(alias):
                    path = Path(command)
                    if path.is_absolute() and not (wsl and path.resolve().suffix.lower() == ".exe"):
                        return TemporaryBrowser(name, command, override.override_reason)
    return override


WSL_TEMPORARY_BROWSER_MISSING = "Temporary mode needs a Chromium-based browser installed inside WSL."
WSL_TEMPORARY_BROWSER_INSTALL = "sudo apt install ./google-chrome-stable_current_amd64.deb"


def _temporary_browser_runtime(home=None, browser=None):
    runtime = _browser_npx(home)
    browser = browser or temporary_browser_selection(home)
    options = ["--executablePath", browser.executable] if browser.executable else []
    if sys.platform == "linux" and running_in_wsl():
        # Pin a Linux executable so Puppeteer cannot cross the WSL boundary.
        if not browser.executable:
            raise ToolsError(WSL_TEMPORARY_BROWSER_MISSING)
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            options.append("--headless")
    return runtime, options


def check_managed_browser_config(codex_config):
    servers = (codex_config or {}).get("mcp_servers") or {}
    if not isinstance(servers, dict):
        raise ToolsError("The inherited MCP configurations are invalid.")
    restrictions = {"enabled_tools", "disabled_tools", "tools", "default_tools_approval_mode"}
    if any(isinstance(value, dict) and _codex_chrome_server(name, value)
           and restrictions.intersection(value) for name, value in servers.items()):
        raise ToolsError("An inherited browser MCP has tool restrictions. Configure My Browser separately.")


def _managed_browser_mcp(browser, codex_config=None):
    check_managed_browser_config(codex_config)
    check_personal_browser(browser)
    wsl = sys.platform == "linux" and running_in_wsl()
    runtime = _windows_browser_npx() if wsl else _browser_npx()
    try:
        directory = _personal_browser_registry()["personal_browser_directory"](browser, wsl=wsl)
    except ValueError as error:
        raise ToolsError(str(error)) from error
    return _browser_mcp_definition(runtime, ["--autoConnect", f"--userDataDir={directory}"])


def _browser_mcp_definition(runtime, options):
    package = f"chrome-devtools-mcp@{CHROME_DEVTOOLS_VERSION}"
    args = [*runtime.get("args", ()), "-y", package, *options, "--no-usage-statistics"]
    return "chrome-devtools", _with_windows_interop({**runtime, "args": args})


def _browser_mcp(mode, codex_config=None):
    if mode == "personal" and codex_config is not None:
        configured = _native_codex_browser(codex_config, explicit=True)
        if configured:
            if not _personal_chrome(configured[1]):
                raise ToolsError("My Browser requires Chrome DevTools with autoConnect")
            return configured
    if mode == "temporary":
        runtime, browser_args = _temporary_browser_runtime()
        options = ["--isolated", *browser_args]
    else:
        runtime = (_windows_browser_npx() if sys.platform == "linux" and running_in_wsl() else _browser_npx())
        options = ["--autoConnect"]
    return _browser_mcp_definition(runtime, options)


def browser_mcp_for_tools(tools, codex_config=None, *, shared=None):
    """The browser server of a selection.

    One roster passes the same ``shared`` dict for all its rows: finding a browser on
    Windows starts programs there, and has the same answer for every row. A launch or
    a resume passes none and looks for itself.
    """
    personal = tools.get("personal_browser")
    mode = tools["browser_mode"]
    if shared is not None:
        if personal:
            check_managed_browser_config(codex_config)
        key = mode, personal
        if key not in shared:
            try:
                shared[key] = browser_mcp_for_tools(tools)
            except ToolsError as error:
                shared[key] = str(error)
        if isinstance(shared[key], str):
            raise ToolsError(shared[key])
        return copy.deepcopy(shared[key])
    if personal:
        return _managed_browser_mcp(personal, codex_config)
    return _browser_mcp(mode) if codex_config is None else _browser_mcp(mode, codex_config)


def launch_browser_modes(codex_config, *, home=None, unavailable=None, temporary_info=None,
                         legacy_new_spawn=True, sandbox="off", standalone=False,
                         ego_sandboxes=None, managed_resume=False):
    choices = {key: ["off"] for key in ("claude-code", "codex", "dsh", "hermes")}
    browser = temporary_browser_selection(home)
    if temporary_info is not None and browser.override_reason:
        temporary_info["override_reason"] = browser.override_reason
    try:
        _temporary_browser_runtime(home, browser)
    except ToolsError as error:
        have_temporary = False
        if unavailable is not None:
            detail = {"reason": str(error)}
            if str(error) == WSL_TEMPORARY_BROWSER_MISSING:
                detail.update(
                    instruction="On x86-64 Ubuntu, download the official Chrome .deb and run this in its folder.",
                    command=WSL_TEMPORARY_BROWSER_INSTALL,
                )
            unavailable["temporary"] = detail
    else:
        have_temporary = True
        if temporary_info is not None and browser.name:
            temporary_info["name"] = browser.name
        for modes in choices.values():
            modes.append("temporary")
    choices["claude-code"].append("personal")
    for key in ("codex", "dsh"):
        try:
            if key == "codex":
                codex_apply(copy.deepcopy(codex_config), normalize(tools={"browser_mode": "personal"}))
            else:
                _browser_mcp("personal", codex_config)
        except ToolsError:
            continue
        choices[key].append("personal")
    choices["hermes"] = list(choices["dsh"])
    choices["antigravity"] = []
    inherited = None
    agy_reason = "Browser modes are unavailable for Antigravity on this platform."
    if sys.platform in {"darwin", "linux"}:
        try:
            inherited = _agy_inherited_servers(
                (home or Path.home()) / ".gemini" / "config" / "mcp_config.json", "global")
            agy_reason = "Antigravity already has a global browser MCP configured."
        except ToolsError as error:
            agy_reason = str(error)
        if inherited is not None and not _agy_managed_browser_conflict(inherited):
            choices["antigravity"] = ["off"]
            if have_temporary:
                choices["antigravity"].append("temporary")
            try:
                _browser_mcp("personal")
            except ToolsError:
                pass
            else:
                choices["antigravity"].append("personal")
    elif unavailable is not None:
        unavailable["antigravity"] = agy_reason
    ego = ego_state(home)
    ego_unavailable = {}
    ego_sandboxes = ego_sandboxes or {}
    for key, modes in choices.items():
        effective_sandbox = ego_sandboxes.get(key, {
            "codex": "workspace-write", "dsh": "workspace-write", "hermes": "inherit",
            "antigravity": "inherit",
        }.get(key, sandbox))
        reason = ego_harness_reason(key, legacy_new_spawn=legacy_new_spawn,
                                    sandbox=effective_sandbox, standalone=standalone,
                                    managed_resume=managed_resume)
        reason = reason or ego_reason(ego["state"])
        if reason:
            ego_unavailable[key] = reason
        else:
            modes.append("ego")
    if unavailable is not None and ego_unavailable:
        unavailable["ego"] = {"reason": ego_unavailable.get("claude-code", ""),
                              "harness_reasons": ego_unavailable}
    return choices


def native_plan(spec: dict, *, cwd: str, claude_json: str,
                codex_config: dict | None = None,
                transports=("stdio", "http"),
                tool_filtering=False, tool_approval=False,
                managed_screen: dict | None = None,
                platform: str | None = None, managed_ego=False) -> dict:
    """Project the same selection; refuse any promise the CLI cannot express."""
    spec = normalize(spec.get('base'), spec.get('tools'), platform=platform)
    tools = spec['tools']
    if tools.get('browser_mode') == 'ego' and ego_on_wsl() and not managed_ego:
        raise ToolsError("ego lite on WSL2 requires a managed native launch.")
    screen = tools.get('screen')
    if screen and screen['server'] is None:
        raise ToolsError('native_mcp_selection_unsupported: built-in computer use')
    names = list(tools.get('mcp', ()))
    servers, approved, enabled = {}, {}, {}
    mode = tools.get('browser_mode')
    managed_browser = None
    # The plain native MCP selection copies the transport without requesting
    # per-tool auto-approval, which these clients cannot express.
    plain_chrome = 'chrome-devtools' in names and 'chrome-devtools' not in tools.get('approve_all', ())
    selected_chrome = _native_codex_browser(codex_config or {}, explicit=True) if plain_chrome else None
    if selected_chrome and selected_chrome[0] != 'chrome-devtools' and selected_chrome[0] in names:
        raise ToolsError('native_mcp_selection_unsupported: Chrome selected twice')
    codex_browser = None
    if (spec['base'] == 'default' and mode is None and not tools.get('browser_off')) or 'browser' in tools:
        codex_browser = _native_codex_browser(codex_config or {})
    if mode in ('temporary', 'personal'):
        name, definition = browser_mcp_for_tools(tools, codex_config)
        if name in names:
            raise ToolsError("Select one browser server")
        servers[name] = definition
        managed_browser = name
    if spec['base'] == 'default' and codex_browser:
        servers[codex_browser[0]] = codex_browser[1]
    if not (tools.keys() - {"efficient_file_io"}):
        return dict(servers=servers, inherit=spec['base']!='mail-only', approved={}, enabled_tools={})
    settings = _load_claude_settings(claude_json)
    if screen:
        names.append(screen['server'])
    browser_server = None
    if 'browser' in tools:
        if tools['browser'].get('device'):
            raise ToolsError('native_mcp_selection_unsupported: Chrome device')
        codex_browser = _native_codex_browser(codex_config or {}, explicit=True) \
            if (codex_config or {}).get('mcp_servers') else None
        if codex_browser:
            browser_server = codex_browser[0]
            entry = table_entry(codex_browser[1])
            if entry is None or entry[0] not in NAME_CLASSIFIED:
                raise ToolsError('native_mcp_selection_unsupported: unclassified Codex browser')
        else:
            combined = dict(settings.get('mcpServers') or {})
            combined.update(_project_entry(settings,cwd).get('mcpServers') or {})
            browser_server = codex_browser_server(combined)
        names.append(browser_server)
    for name in dict.fromkeys(names):
        if name == SCREEN_SERVER:
            if managed_screen is not None:
                servers[name] = managed_screen
            continue
        if name == 'chrome-devtools' and selected_chrome is not None:
            name, definition = selected_chrome
        elif codex_browser and name == browser_server:
            definition = codex_browser[1]
        else:
            definition = _copyable_definition(name, settings, cwd)
        if mode and _codex_chrome_server(name, definition):
            raise ToolsError("Select one browser server")
        _check_screen_source(spec, name, definition, platform=platform)
        if definition.get('type','stdio') not in transports:
            raise ToolsError('native_mcp_transport_unsupported')
        if _codex_chrome_server(name, definition):
            definition = _with_windows_interop(definition)
        allow, hide = _approval(spec, name, definition, browser_server)
        if allow and not tool_approval:
            raise ToolsError('native_mcp_approval_unsupported')
        if hide and not tool_filtering:
            raise ToolsError('native_mcp_filter_unsupported')
        servers[name] = definition
        if allow:
            approved[name] = allow
        if hide:
            enabled[name] = allow
    plan = dict(servers=servers, inherit=spec['base']!='mail-only', approved=approved,
                enabled_tools=enabled)
    if mode is not None:
        plan["browser_mode"] = mode
        if managed_browser is not None:
            plan["managed_browser"] = managed_browser
    if screen_mode(spec) is not None:
        plan["managed_screen"] = list(_screen_tools(platform))
    return plan


def mail_alias_names(settings: dict) -> list[str]:
    """ORRERY Mail names the user already uses, all claimed by the child's proxy.

    The proxy is published under each name the user's settings use for a direct
    Mail connection: --mcp-config overrides a same-named server (measured), and
    the model otherwise reaches for the name it knows."""
    names = {"orrery-mail"}
    scopes = [settings.get("mcpServers")]
    projects = settings.get("projects")
    if isinstance(projects, dict):
        scopes += [scope.get("mcpServers") for scope in projects.values()
                   if isinstance(scope, dict)]
    for scope in scopes:
        if isinstance(scope, dict):
            names.update(name for name in scope
                         if isinstance(name, str) and looks_like_agent_mail(name))
    return sorted(names)


def agy_validate_selection(spec, *, home=None, cwd=None):
    """Check Antigravity's inherited servers without creating launch state."""
    check_provider(spec, "gemini")
    if sys.platform not in {"darwin", "linux"}:
        return
    if home is None:
        home = Path.home()
    # Antigravity loads global servers alongside workspace entries even when
    # the workspace disables the same name. Detect this before launching.
    mode = spec["tools"].get("browser_mode")
    configs = [("global", home / ".gemini" / "config" / "mcp_config.json")]
    if cwd is not None:
        configs.append(("workspace", Path(cwd) / ".agents" / "mcp_config.json"))
    for scope, path in configs:
        inherited = _agy_inherited_servers(path, scope)
        if mode and _agy_managed_browser_conflict(inherited):
            raise ToolsError(f"Disable the {scope} Antigravity browser MCP before selecting a Browser mode")
        for name, definition in inherited.items():
            if (isinstance(definition, dict) and definition.get("disabled") is not True
                    and (_cua_server(name, definition) or _native_desktop_server(name, definition))):
                raise ToolsError(f"Disable the {scope} Antigravity MCP server {name!r} before launching this child; "
                                 "ORRERY uses orrery-screen for Computer use")


def agy_config(mail_command, spec, *, runtime, project, child, mail_env, home=None):
    """Project managed MCP servers into an Antigravity workspace."""
    return agy_launch_config(mail_command, spec, runtime=runtime, project=project, child=child,
                             mail_env=mail_env, generation=uuid.uuid4().hex, home=home)[0]


def agy_launch_config(mail_command, spec, *, runtime, project, child, mail_env, generation,
                      home=None, cwd=None, resume_from=None):
    agy_validate_selection(spec, home=home, cwd=cwd)
    servers = {"orrery-mail": {"command": mail_command, "args": []}}
    mode = spec["tools"].get("browser_mode")
    if mode in ("temporary", "personal"):
        name, definition = browser_mcp_for_tools(spec["tools"])
        servers[name] = definition
    if sys.platform != "darwin" and not (sys.platform == "linux" and running_in_wsl()):
        return {"mcpServers": servers}, None
    state = _screen_state()
    mode_for_screen = screen_mode(spec)
    try:
        origin = f"http://127.0.0.1:{int(os.environ.get('AGENTSTACK_PORT', '8770'))}" if mode_for_screen else None
        screen, screen_mode_for_launch = state["launch_definition"](
            runtime, project, child, generation, mode_for_screen,
            origin=origin, mail_env=mail_env, resume_from=resume_from)
    except (OSError, ValueError) as exc:
        raise ToolsError(str(exc)) from exc
    if screen is not None:
        servers[SCREEN_SERVER] = {**screen, "enabledTools": list(state["TOOLS"])}
    return {"mcpServers": servers}, screen_mode_for_launch


def _agy_inherited_servers(path, scope):
    try:
        raw = path.read_text()
        if not raw.strip():
            return {}
        inherited = json.loads(raw).get("mcpServers", {})
    except FileNotFoundError:
        inherited = {}
    except (ValueError, AttributeError) as exc:
        raise ToolsError(f"Cannot check Antigravity's {scope} MCP servers") from exc
    if not isinstance(inherited, dict):
        raise ToolsError(f"Cannot check Antigravity's {scope} MCP servers")
    return inherited


def _agy_managed_browser_conflict(servers):
    return any(isinstance(value, dict) and value.get("disabled") is not True
               and (_codex_chrome_server(name, value)
                    or (isinstance(value.get("command"), str)
                        and os.path.basename(value["command"]) == "chrome-devtools-mcp"))
               for name, value in servers.items())


def claude_config(proxy: dict, *, claude_json: str, servers: dict | None = None) -> dict:
    """The child's --mcp-config: the Mail proxy under every Mail name, plus
    the selected servers. Used by both the launcher and the dashboard resume."""
    try:
        settings = _load_claude_settings(claude_json)
    except ToolsError:
        settings = {}
    config = {name: proxy for name in mail_alias_names(settings)}
    for name, definition in (servers or {}).items():
        if name in config:
            raise ToolsError(f"MCP server {name!r} collides with ORRERY Mail")
        config[name] = definition
    return {"mcpServers": config}


def write_private_json(path: str, payload: dict) -> None:
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".child-tools.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# --------------------------------------------------------------------------- #
# Codex
# --------------------------------------------------------------------------- #
def _codex_chrome_server(name: str, definition: dict) -> bool:
    return name == "chrome-devtools" or _direct_chrome_package(definition) is not None


def claude_mcp_definitions(claude_json: str, cwd: str) -> dict:
    settings = _load_claude_settings(claude_json)
    user = settings.get("mcpServers")
    project = _project_entry(settings, cwd).get("mcpServers")
    return {**(user if isinstance(user, dict) else {}), **(project if isinstance(project, dict) else {})}


def change_permission(tools: dict, permission: dict, definitions: dict | None, *, managed_screen: bool = False) -> dict:
    """Patch the requested permissions in a saved, normalized selection."""
    definitions = definitions if isinstance(definitions, dict) else {}

    def definition(name):
        value = definitions.get(name)
        return value if isinstance(value, dict) else {}

    screen = tools.get("screen", {}).get("server")
    if screen and _codex_chrome_server(screen, definition(screen)):
        raise ToolsError("The saved screen and browser share an MCP server")

    changed = dict(tools)
    mcp = list(tools.get("mcp", ()))
    removed = set()
    if "computer_use" in permission:
        mode = permission["computer_use"]
        removed = {name for name in mcp if _cua_server(name, definition(name))}
        changed.pop("screen", None)
        changed.pop("screen_off", None)
        if sys.platform == "darwin":
            removed.add(SCREEN_SERVER)
            if mode == "off":
                if SCREEN_SERVER not in mcp:
                    mcp.append(SCREEN_SERVER)
                removed.discard(SCREEN_SERVER)
            else:
                changed["screen"] = {"server": SCREEN_SERVER, "access": "read" if mode == "view" else "operate"}
        elif mode == "off":
            # Persist the choice even when there is no relay in the new launch.
            changed["screen_off"] = True
        elif mode == "view" or (mode == "control" and (managed_screen or screen == SCREEN_SERVER or SCREEN_SERVER in mcp)):
            changed["screen"] = {"server": SCREEN_SERVER, "access": "read" if mode == "view" else "operate"}
        elif mode == "control":
            direct = next((name for name in mcp if name in removed), "cua-driver")
            if direct not in mcp:
                mcp.append(direct)
            removed.discard(direct)
    if "browser_mode" in permission:
        if tools.get("chrome_extension"):
            raise ToolsError("Disable the separately configured Chrome extension before changing Browser use")
        changed.pop("browser", None)
        changed.pop("browser_off", None)
        changed.pop("personal_browser", None)
        changed["browser_mode"] = permission["browser_mode"]
        if "personal_browser" in permission:
            changed["personal_browser"] = permission["personal_browser"]
        if permission["browser_mode"] != "ego" or {"browser_profile", "browser_auth"} & permission.keys():
            changed.pop("browser_profile", None)
            changed.pop("browser_auth", None)
            for key in ("browser_profile", "browser_auth"):
                if key in permission:
                    changed[key] = permission[key]
        removed.update(name for name in mcp if _codex_chrome_server(name, definition(name)))
    elif permission.get("browser_use") is True:
        changed.pop("browser_off", None)
        changed.pop("browser_mode", None)
        changed.pop("personal_browser", None)
        changed.pop("browser_profile", None)
        changed.pop("browser_auth", None)
        changed.setdefault("browser", {})
        return changed
    elif "browser_use" in permission:
        if tools.get("chrome_extension"):
            raise ToolsError("Disable the separately configured Chrome extension before setting Browser Off")
        changed.pop("browser", None)
        changed.pop("browser_mode", None)
        changed.pop("personal_browser", None)
        changed.pop("browser_profile", None)
        changed.pop("browser_auth", None)
        removed.update(name for name in mcp if _codex_chrome_server(name, definition(name)))

    for key, values in (("mcp", mcp), ("approve_all", tools.get("approve_all", ()))):
        kept = [name for name in values if name not in removed]
        if kept:
            changed[key] = kept
        else:
            changed.pop(key, None)
    return changed


def codex_browser_server(servers: dict) -> str:
    """The name of the user's browser MCP server in a Codex config.toml.

    ``chrome-devtools`` when it is there, else the one server whose command
    runs chrome-devtools-mcp."""
    found = [name for name, definition in servers.items()
             if isinstance(definition, dict)
             and name != "agentstack" and not looks_like_agent_mail(name)
             and _codex_chrome_server(name, definition)]
    if "chrome-devtools" in found:
        return "chrome-devtools"
    if len(found) == 1:
        return found[0]
    raise ToolsError(
        "tools.browser for a Codex child needs the user's chrome-devtools MCP "
        "server in config.toml (a [mcp_servers.chrome-devtools] table, or one "
        "server that runs chrome-devtools-mcp)"
        + (": several match" if found else ""))


def codex_apply(config: dict, spec: dict, *, managed_screen: dict | None = None,
                shared_browsers=None) -> None:
    """Apply a selection to a child's parsed config.toml, in place.

    The base (mail-only = the orrery-only profile) is applied by the caller
    first; this enables the selected servers, exposes and approves only the
    table's screen tools of the screen server, and approves every tool of a
    server in approve_all. Selected non-Mail servers must initialize before
    the task starts. A server-wide approval is never written."""
    spec = normalize(spec["base"], spec["tools"])
    tools = spec["tools"]
    mode = tools.get("browser_mode")
    check_provider(spec, "codex")
    mac = sys.platform == "darwin"
    servers = config.get("mcp_servers")
    if not isinstance(servers, dict):
        servers = {}
    names = list(tools.get("mcp", ()))
    screen = tools.get("screen")
    if screen is not None:
        names.append(screen["server"])
    for name, server in list(servers.items()):
        if mac and isinstance(server, dict) and _native_desktop_server(name, server):
            if name in names:
                raise ToolsError("Use orrery-screen for Computer use on macOS")
            servers[name] = {**server, "enabled": False}
        elif name in names:
            if mode and isinstance(server, dict) and _codex_chrome_server(name, server):
                raise ToolsError("Select one browser server")
            _check_screen_source(spec, name, server)
        elif isinstance(server, dict) and (
                _cua_server(name, server) or _codex_chrome_server(name, server)):
            servers[name] = {**server, "enabled": False}
    plugins = config.get("plugins")
    if not isinstance(plugins, dict):
        plugins = {}
    chrome_extension = "chrome_extension" in tools
    if chrome_extension and not isinstance(plugins.get(CODEX_CHROME_PLUGIN), dict):
        raise ToolsError(f"Plugin {CODEX_CHROME_PLUGIN!r} is not in the user's Codex config.toml")
    for plugin_id, plugin in plugins.items():
        if not isinstance(plugin, dict):
            continue
        plugin_servers = plugin.get("mcp_servers")
        known_cua = isinstance(plugin_servers, dict) and any(
            _cua_server(name, definition) for name, definition in plugin_servers.items()
        )
        blocked = (_cua_server(plugin_id.split("@", 1)[0]) or known_cua
                   or (mac and plugin_id == CODEX_NATIVE_CUA_PLUGIN)
                   or (not mac and screen_mode(spec) is not None
                       and not plugin_id.startswith("agentstack-codex-app@")))
        if plugin_id == CODEX_CHROME_PLUGIN:
            if chrome_extension and blocked:
                raise ToolsError("chrome-extension cannot be combined with a direct Cua Driver server in the plugin")
            plugin["enabled"] = chrome_extension
        elif blocked:
            plugin["enabled"] = False
    if SCREEN_SERVER in names:
        names.remove(SCREEN_SERVER)
        if managed_screen is not None:
            screen_tools = _screen_tools()
            servers[SCREEN_SERVER] = {
                **managed_screen, "enabled": True, "required": True, "startup_timeout_sec": 60,
                "enabled_tools": list(screen_tools),
                "tools": {name: {"approval_mode": "approve"} for name in screen_tools},
            }
            config["mcp_servers"] = servers
    browser_server = None
    personal = tools.get("personal_browser")
    if mode == "temporary" or personal:
        browser_server, definition = browser_mcp_for_tools(tools, config, shared=shared_browsers)
        servers[browser_server] = definition
        config["mcp_servers"] = servers
        names.append(browser_server)
    elif "browser" in tools or mode == "personal":
        if mode == "personal":
            try:
                browser_server = codex_browser_server(servers)
            except ToolsError:
                if any(isinstance(value, dict) and _codex_chrome_server(name, value) for name, value in servers.items()):
                    raise
                browser_server, definition = browser_mcp_for_tools(tools, shared=shared_browsers)
                servers[browser_server] = definition
                config["mcp_servers"] = servers
            if not _personal_chrome(servers[browser_server]):
                raise ToolsError("My Browser requires Chrome DevTools with autoConnect")
        else:
            browser_server = codex_browser_server(servers)
        servers[browser_server] = _with_windows_interop(servers[browser_server])
        entry = table_entry(servers[browser_server])
        if entry is None or entry[0] not in NAME_CLASSIFIED:
            raise ToolsError(
                f"MCP server {browser_server!r} does not run chrome-devtools-mcp "
                "directly (a wrapper script is not classified), so its tools "
                "cannot be approved for tools.browser; run it as "
                "npx chrome-devtools-mcp[@version]")
        if browser_server not in names:
            names.append(browser_server)
    for name in names:
        server = servers.get(name)
        if not isinstance(server, dict):
            raise ToolsError(
                f"MCP server {name!r} is not in the user's Codex config.toml")
        server["enabled"] = True
        if name != "agentstack" and not looks_like_agent_mail(name):
            server["required"] = True
            # Codex defaults to 10s; npx / WSL uvx.exe may still be starting.
            # Give explicitly selected tools at least 60s, retaining longer
            # user timeouts and the milliseconds alias without writing both.
            key = ("startup_timeout_ms" if "startup_timeout_ms" in server
                   and "startup_timeout_sec" not in server else "startup_timeout_sec")
            timeout = server.get(key, 0)
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise ToolsError(f"MCP server {name!r} has a non-numeric {key}")
            server[key] = max(timeout, 60000 if key.endswith("_ms") else 60)
    for name in names:
        server = servers[name]
        exposed, hidden = _approval(spec, name, server, browser_server)
        if name == browser_server and name not in tools.get("approve_all", ()) \
                and not exposed:
            raise ToolsError(
                f"MCP server {name!r} does not run chrome-devtools-mcp "
                "directly (a wrapper script is not classified), so its tools "
                "cannot be approved for tools.browser; run it as "
                "npx chrome-devtools-mcp[@version]")
        restrict = name not in tools.get("approve_all", ()) and (
            name == browser_server
            or (screen is not None and screen["server"] == name))
        if hidden or (restrict and exposed):
            # A browser or screen selection: publish only those tools, approved.
            server["enabled_tools"] = exposed
            server.pop("default_tools_approval_mode", None)
            server["tools"] = {tool: {"approval_mode": "approve"} for tool in exposed}
            continue
        if exposed:
            tools_table = server.get("tools")
            if not isinstance(tools_table, dict):
                tools_table = server["tools"] = {}
            for tool in exposed:
                current = tools_table.get(tool)
                if not isinstance(current, dict):
                    current = tools_table[tool] = {}
                current["approval_mode"] = "approve"


def write_codex_record(path: str, spec: dict) -> None:
    write_private_json(path, {"version": CODEX_RECORD_VERSION, **spec})


def read_codex_record(path: str) -> dict | None:
    """The selection a Codex child was started with, None when it had none."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    import stat
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() \
            or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > MAX_RECORD_BYTES:
        raise ToolsError("the Codex tools record is not a private regular file")
    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError) as exc:
        raise ToolsError("the Codex tools record is not valid JSON") from exc
    if not isinstance(record, dict) or record.get("version") != CODEX_RECORD_VERSION:
        raise ToolsError("the Codex tools record has an unknown schema")
    spec = normalize(record.get("base"), record.get("tools"))
    check_provider(spec, "codex")
    return spec


# --------------------------------------------------------------------------- #
# WSL: which Windows session will the screen server run in?
# --------------------------------------------------------------------------- #
def running_in_wsl(environ: dict | None = None) -> bool:
    environ = os.environ if environ is None else environ
    return bool(environ.get("WSL_DISTRO_NAME")) or os.path.exists(
        "/proc/sys/fs/binfmt_misc/WSLInterop")


def windows_session_warning(spec: dict, *, environ: dict | None = None,
                            timeout: float = 5.0) -> str:
    """A warning when a screen server on WSL would run without a desktop.

    Measured 2026-10-01: a Windows process started from WSL runs in the
    Windows session of the WSL instance. WSL started over ssh is in session 0
    (no desktop): Windows-MCP's Screenshot fails with "screen grab failed".
    Started from a tmux server inside an RDP session it runs in that session
    and works. The probe runs from the launcher's process; a child in a tmux
    server that was started elsewhere can be in another session, so this is
    a warning, not a stop."""
    screen = spec["tools"].get("screen")
    if screen is None or screen["server"] in (None, SCREEN_SERVER) or not running_in_wsl(environ):
        return ""
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
             "[System.Diagnostics.Process]::GetCurrentProcess().SessionId"],
            capture_output=True, text=True, timeout=timeout, check=False,
            stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ("Warning: could not ask Windows which session this WSL runs in "
                "(powershell.exe); if screenshots fail, start the tmux server "
                "from inside an RDP or console session, not over ssh.")
    session = result.stdout.strip()
    if session == "0":
        return ("Warning: this WSL runs in Windows session 0, which has no desktop "
                "(WSL was started over ssh or as a service). The screen server "
                f"{screen['server']!r} will start but screenshots fail (\"screen "
                "grab failed\"). Start the tmux server from inside an RDP or "
                "console session and launch the child there.")
    return ""


# --------------------------------------------------------------------------- #
# prompt
# --------------------------------------------------------------------------- #
def efficient_file_io_prompt(tools: dict) -> str:
    if not tools.get("efficient_file_io"):
        return ""
    return ("Read the relevant ranges together so you can avoid reopening the same file. "
            "Hold a file reservation for every edit. For mechanical changes across files, such as renames "
            "or replacements, reserve every target before running a script. Write only to reserved paths, "
            "then verify the affected paths and replacement counts. Use native file editing tools for all other edits.")


def prompt_text(spec: dict, provider: str, standalone: bool = False) -> str:
    if not restrictive(spec):
        return ""
    report_to = "the operator" if standalone else "your parent agent"
    given = _describe(spec, provider)
    if spec["base"] == "mail-only":
        head = ("Tools: base mail-only limits added MCP servers to authenticated ORRERY Mail"
                + (" and these explicit selections: " + ", ".join(given) if given else "") + ".")
    elif given:
        head = ("Tools: in addition to the default ones, this child was given "
                + ", ".join(given) + ".")
    else:
        head = "Tools: the harness's standard tool configuration is in use."
    mode = spec["tools"].get("browser_mode")
    if spec["base"] == "mail-only" or spec["tools"].get("browser_off") or mode == "off":
        head += " Use the harness's built-in tools, including web search or fetch when available."
    if spec["tools"].get("browser_off") or mode == "off":
        head += " The browser integration is off for this launch."
    elif mode == "ego":
        profile = spec["tools"].get("browser_profile")
        wsl = ego_on_wsl()
        binary = "ego-browser" if wsl else shlex.quote(ego_binary() or "ego-browser")
        if not profile:
            head += (" The ego lite profile is missing for this launch. Do not create a "
                     "task space; report this to " + report_to + " and stop.")
        else:
            head += (
                " The Browser setting is ego lite, profile id " + profile + ". Use only "
                "this browser. Run each script through " + binary + " nodejs with the script "
                "on stdin (a quoted here-document: " + binary + " nodejs <<'EOF', then the "
                "script, then a line EOF). Write no script file. "
                "Pass profileId only when creating the task space. "
                "If you cannot use the assigned profile to create it, stop and report. "
                "The first script creates the space and reads the page. "
                "const task = await taskSpace(\"orrery/<child>/<slug>\", {profileId: \""
                + profile + "\"}); const page = task.page(\"p1\"); await page.goto(\"https://...\"); "
                "console.log(await page.snapshot()); "
                "After the last output, run a separate script that reopens the same space "
                "by name without profileId and finishes it. "
                "const task = await taskSpace(\"orrery/<child>/<slug>\"); await task.finish({ keep: [] }); "
                "Use only this API (help(\"page.click\") for the rest); do not import Playwright "
                "or call locator()/route(). If a call fails, stop; do not switch to Chrome, "
                "another profile, or a new space. For login/CAPTCHA/2FA call task.handOff() and stop.")
            if wsl:
                head += (r" When saving files or screenshots, give ego lite a Windows path. "
                         r"Run `wslpath -w` on the Linux path first (a drive path such as `C:/...` "
                         r"or a UNC path such as `\\wsl.localhost\...`), or omit `path` and convert "
                         r"the returned Windows path with `wslpath -u`. Never pass raw Linux paths "
                         r"such as `/tmp/...` or `/mnt/c/...` directly. Windows interprets them under "
                         r"`C:\tmp\...` or `C:\mnt\c\...`. `nodejs` output can arrive on stderr.")
    elif personal := spec["tools"].get("personal_browser"):
        label = _personal_browser_registry()["PERSONAL_BROWSERS"][personal][0]
        head += (f" My Browser uses {label} through chrome-devtools MCP. If the browser "
                 "asks for debugging approval, wait for the operator to choose Allow.")
    elif mode == "temporary":
        browser = temporary_browser_selection()
        head += (f" The Browser setting is Temporary {browser.name or 'browser'} (isolated)."
                 if browser.executable and browser.name != "Chrome"
                 else " The Browser setting is Temporary Chrome.")
    elif mode == "personal":
        head += " The Browser setting is My Browser."
        if provider != "claude":
            head += (' If Chrome shows “Allow remote debugging?”, wait for the operator to allow '
                     'the connection. If the browser tool times out connecting, report that to ' + report_to + '.')
    screen = spec["tools"].get("screen")
    if screen_mode(spec) is not None:
        head += " The operator can change the orrery-screen permission while this child is running."
    elif screen is not None and screen["access"] == "read":
        head += (" The computer use tools are read only: do not click, type or "
                 "open applications.")
    if spec["tools"].get("approve_all"):
        head += (" Every tool of " + ", ".join(spec["tools"]["approve_all"])
                 + " is approved, including tools that run arbitrary code on that "
                 "host: use only what the task needs.")
    codex_browser = provider == "codex" and ("browser" in spec["tools"] or mode == "personal")
    if codex_browser:
        head += (" Browser approves all known chrome-devtools tools, including "
                 "arbitrary JavaScript, saving host files and uploading local files.")
    if (codex_browser or mode == "temporary" or spec["tools"].get("personal_browser")
            or (mode == "personal" and provider != "claude")
            or "chrome-devtools" in spec["tools"].get("mcp", ())):
        head += (" For chrome-devtools take_screenshot, omit filePath to get the image "
                 "inline or a temporary path for large images. "
                 "To save a file, use a unique absolute filename under the MCP server's "
                 "temporary directory (run `node -p \"require('os').tmpdir()\"` in the server's "
                 "environment). Only that directory and client-provided workspace roots "
                 "are allowed. Do not assume /tmp or the worktree is allowed.")
    return (head + " If a tool you need is missing, report it to " + report_to
            + " instead of working around it. This is an instruction, not a "
            "technical lock.")


DEFAULT_TOOL_PROVIDERS = ("claude", "codex", "dsh", "hermes")


def default_tool_selections(selection: str) -> tuple[str, dict[str, str]]:
    """Read the common selection followed by optional ;provider=selection overrides."""
    common, *entries = selection.split(";")
    overrides = {}
    for entry in entries:
        provider, separator, value = entry.partition("=")
        provider = provider.strip()
        if not separator or provider not in DEFAULT_TOOL_PROVIDERS or provider in overrides:
            raise ToolsError("use each provider at most once as ;claude=SPEC, ;codex=SPEC, ;dsh=SPEC or ;hermes=SPEC")
        overrides[provider] = value.strip()
    return common, overrides


def resolve_defaults(selection: str, provider: str, *, cwd: str,
                     chrome: bool = False, chrome_device: str = "",
                     claude_json: str = "", codex_config: dict | None = None,
                     platform: str | None = None) -> dict:
    """Keep applicable installer defaults, without weakening explicit requests.

    Each candidate is checked together with the previously accepted choices.
    Only defaults enter this function; resume records keep the resulting spec
    and are validated normally, without re-reading the installer defaults.
    """
    accepted: list[str] = []
    omitted: list[str] = []
    spec = normalize()
    try:
        common, overrides = default_tool_selections(selection)
        selection = overrides.get(provider, common)
    except ToolsError:
        selection = ""
        omitted.append("Default tools were omitted because the provider override syntax is invalid.")
    for item in selection.split(",") if selection.strip() else []:
        item = item.strip()
        label = "invalid selection"
        try:
            normalize(None, parse_cli([item]))
            label = item  # validated names/device IDs contain no shell delimiters
            candidate = normalize(None, parse_cli(accepted + [item]), platform=platform)
            if screen_mode(candidate) is not None:
                raise ToolsError("orrery-screen requires an explicit child selection")
            check_provider(candidate, provider)
            merge_chrome(candidate, chrome, chrome_device, provider=provider)
            if provider == "codex":
                codex_apply(copy.deepcopy(codex_config or {}), candidate)
            elif provider in ("dsh", "hermes"):
                native_plan(candidate, cwd=cwd, claude_json=claude_json,
                            codex_config=codex_config, platform=platform)
            else:
                claude_plan(candidate, cwd=cwd, chrome=chrome,
                            claude_json=claude_json, platform=platform)
        except (ToolsError, OSError):
            # Do not echo settings contents or exception text (config may hold
            # credentials). The selected tool and omission are sufficient.
            omitted.append(f"Default tool {label} is unavailable on this machine and was omitted.")
            continue
        accepted.append(item)
        spec = candidate
    merged_chrome, device = merge_chrome(spec, chrome, chrome_device, provider=provider)
    return {"spec": spec, "chrome": merged_chrome, "device": device,
            "omitted": omitted}


def native_codex_config(*, resume=None) -> dict:
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))).expanduser()
    return _defaults_codex_config(str(home / 'config.toml'),
                                  os.environ.get('AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY', ''), resume=resume)


def _defaults_codex_config(path: str, overlay: str, *, resume=None) -> dict:
    """Read transport definitions with the same overlay merge as build-home.

    This reads no auth.json or credential file, and never prints config values.
    An unreadable base leaves no applicable MCP defaults; an invalid overlay is
    ignored, matching the build-home overlay contract.
    """
    if resume is None:
        if __package__:
            from . import child_resume as resume
        else:
            import child_resume as resume
    try:
        config_path = Path(path)
        config = resume._toml().loads(config_path.read_text(encoding="utf-8")) \
            if config_path.exists() else {}
    except (OSError, ValueError):
        return {}
    if overlay.strip():
        try:
            extra = resume._toml().loads(Path(overlay).read_text(encoding="utf-8"))
            resume._drop_protected_overlay_tables(extra)
            resume._deep_merge(config, extra)
        except (OSError, ValueError):
            pass
    return config


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def _launch_prompt(spec: dict, provider: str, standalone: bool, tools_only: bool = False) -> str:
    blocks = [prompt_text(spec, provider, standalone)]
    if not tools_only:
        blocks.append(efficient_file_io_prompt(spec["tools"]))
    return "\n\n".join(filter(None, blocks))


def _spec_arg(text: str) -> dict:
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ToolsError("--spec is not JSON") from exc
    if not isinstance(data, dict):
        raise ToolsError("--spec must be an object")
    return normalize(data.get("base"), data.get("tools"))


def main(argv: list[str]) -> int:
    if len(argv) >= 3 and argv[1] in ("ego-exec", "ego-exec-bound"):
        try:
            if argv[1] == "ego-exec-bound":
                if len(argv) < 4:
                    raise EgoError("relay")
                _exec_ego_shim(argv[3], argv[4:], argv[2])
            else:
                _exec_ego_shim(argv[2], argv[3:])
        except EgoError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    parser = argparse.ArgumentParser(prog="child_tools.py")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("parse")
    p.add_argument("--provider", required=True)
    p.add_argument("--base", default=None)
    p.add_argument("--tools", action="append", default=[])
    p.add_argument("--chrome", default="0")
    p.add_argument("--chrome-device", default="")
    p.add_argument("--gemini-interactive", action="store_true")
    p.add_argument("--launch-prompt", choices=("child", "standalone"))
    check_personal = sub.add_parser("check-personal-browser")
    check_personal.add_argument("--spec", required=True)
    validate_defaults = sub.add_parser("validate-defaults")
    validate_defaults.add_argument("selection")
    defaults = sub.add_parser("defaults")
    defaults.add_argument("--selection", required=True)
    defaults.add_argument("--requested-spec", default="")
    defaults.add_argument("--provider", required=True, choices=DEFAULT_TOOL_PROVIDERS)
    defaults.add_argument("--cwd", required=True)
    defaults.add_argument("--chrome", default="0")
    defaults.add_argument("--chrome-device", default="")
    defaults.add_argument("--claude-json", default=os.path.expanduser("~/.claude.json"))
    defaults.add_argument("--codex-config", default="")
    defaults.add_argument("--overlay", default="")
    plan = sub.add_parser("claude-plan")
    plan.add_argument("--spec", required=True)
    plan.add_argument("--cwd", required=True)
    plan.add_argument("--chrome", default="0")
    plan.add_argument("--claude-json", default=os.path.expanduser("~/.claude.json"))
    plan.add_argument("--child-sandbox", choices=("on", "off"))
    plan.add_argument("--ego-legacy-spawn", action="store_true")
    cfg = sub.add_parser("claude-config")
    cfg.add_argument("--spec", default='{}')
    cfg.add_argument("--cwd", default="")
    cfg.add_argument("--chrome", default="0")
    cfg.add_argument("--claude-json", default=os.path.expanduser("~/.claude.json"))
    for name in ("--out", "--runner", "--child", "--project-key", "--token-file",
                 "--mcp-url", "--mail-env", "--runtime-dir", "--bearer-mode"):
        cfg.add_argument(name, required=True)
    cfg.add_argument("--python-bin", default="")
    cfg.add_argument("--parent-agent", default="")
    cfg.add_argument("--standalone", choices=("0", "1"), default="0")
    cfg.add_argument("--screen-generation", default="")
    cfg.add_argument("--program", default="claude-code", choices=("claude-code","dsh","hermes"))
    cfg.add_argument("--ego-legacy-spawn", action="store_true")
    for action in ("ego-prepare", "ego-shell-prefix"):
        ego = sub.add_parser(action)
        ego.add_argument("--spec", required=True)
        ego.add_argument("--runtime-dir", required=True)
        ego.add_argument("--sandbox", required=True)
        ego.add_argument("--provider", default="claude")
        ego.add_argument("--standalone", action="store_true")
        ego.add_argument("--managed-resume", action="store_true")
        if action == "ego-prepare":
            ego.add_argument("--receipt", action="store_true")
    for action in ("ego-verify", "ego-discard"):
        sub.add_parser(action).add_argument("--receipt", required=True)
    agy = sub.add_parser("agy-config")
    for name in ("--out", "--runner", "--child", "--project-key", "--runtime-dir", "--mail-env"):
        agy.add_argument(name, required=True)
    agy.add_argument("--tools", action="append", default=[])
    rec = sub.add_parser("codex-record")
    rec.add_argument("--spec", required=True)
    rec.add_argument("--out", required=True)
    pr = sub.add_parser("prompt")
    pr.add_argument("--spec", required=True)
    pr.add_argument("--provider", required=True)
    pr.add_argument("--standalone", default="0")
    pr.add_argument("--tools-only", action="store_true")
    ws = sub.add_parser("windows-session")
    ws.add_argument("--spec", required=True)
    args = parser.parse_args(argv[1:])
    try:
        if args.command == "validate-defaults":
            common, overrides = default_tool_selections(args.selection)
            for selection in (common, *overrides.values()):
                if selection:
                    normalize(tools=parse_cli([selection]))
            return 0
        if args.command == "defaults":
            config = _defaults_codex_config(args.codex_config, args.overlay) \
                if args.provider != "claude" else None
            result = resolve_defaults(args.selection, args.provider, cwd=args.cwd,
                                      chrome=args.chrome == "1", chrome_device=args.chrome_device,
                                      claude_json=args.claude_json, codex_config=config)
            spec = result["spec"]
            if args.requested_spec:
                requested = _spec_arg(args.requested_spec)["tools"]
                for key in ("efficient_file_io", "claude_extras"):
                    if key in requested:
                        spec["tools"][key] = requested[key]
            sys.stdout.write("|".join((
                json.dumps(spec, sort_keys=True, separators=(",", ":")),
                "1" if result["chrome"] else "0", result["device"],
                "true" if restrictive(spec) else "false", " ".join(result["omitted"]))) + "\n")
            return 0
        if args.command == "parse":
            tools = parse_cli(args.tools)
            spec = normalize(args.base or None, tools)
            check_provider(spec, args.provider)
            if (args.provider in {"gemini", "agy", "antigravity"} and not args.gemini_interactive
                    and ego_on_wsl() and spec["tools"].get("browser_mode") == "ego"):
                raise ToolsError("ego lite on WSL2 requires a managed interactive Antigravity launch.")
            chrome, device = merge_chrome(spec, args.chrome == "1", args.chrome_device, provider=args.provider)
            sys.stdout.write(json.dumps(spec, sort_keys=True, separators=(",", ":"))
                             + "\t" + ("true" if restrictive(spec) else "false")
                             + "\t" + ("1" if chrome else "0") + "\t" + device + "\n")
            if args.launch_prompt:
                sys.stdout.write(_launch_prompt(spec, args.provider, args.launch_prompt == "standalone"))
            return 0
        if args.command == "check-personal-browser":
            check_personal_browser(_spec_arg(args.spec)["tools"].get("personal_browser"))
            return 0
        if args.command == "claude-plan":
            spec = _spec_arg(args.spec)
            result = claude_plan(spec, cwd=args.cwd,
                                 chrome=args.chrome == "1", claude_json=args.claude_json,
                                 legacy_ego_spawn=args.ego_legacy_spawn)
            flags = result["flags"]
            if args.child_sandbox is not None:
                flags = claude_child_flags(flags, spec, sandbox=args.child_sandbox == "on", cwd=args.cwd)
            sys.stdout.write(shlex.join(flags) + "\n")
            return 0
        if args.command in ("ego-prepare", "ego-shell-prefix"):
            prepare = prepare_ego_shim if args.command == "ego-prepare" else ego_shell_prefix
            result = prepare(_spec_arg(args.spec), args.runtime_dir, provider=args.provider,
                             sandbox=args.sandbox, standalone=args.standalone,
                             managed_resume=args.managed_resume)
            if isinstance(result, EgoShim):
                identity = f"{result.device}:{result.inode}:{result.file_device}:{result.file_inode}"
                print(f"{identity} {result.path}" if args.receipt else result.path)
            elif result:
                print(result)
            return 0
        if args.command in ("ego-verify", "ego-discard"):
            match = re.fullmatch(r"([0-9]+):([0-9]+):([0-9]+):([0-9]+) (.+)", args.receipt, re.DOTALL)
            if not match:
                raise ToolsError("ego_shim_path: invalid shim receipt")
            *identity, path = match.groups()
            shim = EgoShim(path, *map(int, identity))
            if args.command == "ego-verify":
                verify_ego_shim(shim)
            else:
                discard_ego_shim(shim)
            return 0
        if args.command == "claude-config":
            spec = _spec_arg(args.spec)
            managed_screen = screen_definition(
                spec, args.runtime_dir, args.project_key, args.child, args.screen_generation,
                mail_env=args.mail_env,
            )
            servers: dict = {}
            if restrictive(spec):
                servers = claude_plan(spec, cwd=args.cwd, chrome=args.chrome == "1",
                                      claude_json=args.claude_json, managed_screen=managed_screen,
                                      legacy_ego_spawn=args.ego_legacy_spawn)["servers"]
            env = dict(
                AGENTSTACK_PROXY_AGENT_NAME=args.child,
                AGENTSTACK_PROXY_TOKEN_FILE=args.token_file,
                AGENTSTACK_PROXY_PROGRAM=args.program,
                AGENTSTACK_PROJECT_KEY=args.project_key,
                AGENTSTACK_MCP_URL=args.mcp_url,
                AGENTSTACK_MAIL_ENV=args.mail_env,
                # The MCP client starts the proxy with this table only, not the
                # child's shell environment (see spawn_child.sh, 2026-09-03).
                AGENTSTACK_MAIL_HTTP_BEARER_MODE=args.bearer_mode,
                AGENTSTACK_RUNTIME_DIR=args.runtime_dir,
            )
            if args.python_bin:
                env["AGENTSTACK_PYTHON"] = args.python_bin
            # The proxy reports this as lineage.parent_agent (standalone: none).
            if args.parent_agent:
                env["AGENTSTACK_PROXY_PARENT_AGENT"] = args.parent_agent
            if args.standalone == "1":
                if args.parent_agent:
                    raise ToolsError("a standalone child cannot also name a parent")
                env["AGENTSTACK_PROXY_STANDALONE"] = "1"
            proxy = dict(command=args.runner, args=[], env=env)
            write_private_json(args.out, claude_config(
                proxy, claude_json=args.claude_json, servers=servers))
            return 0
        if args.command == "agy-config":
            spec = normalize(tools=parse_cli(args.tools))
            config = agy_config(args.runner, spec, runtime=args.runtime_dir,
                                project=args.project_key, child=args.child, mail_env=args.mail_env)
            write_private_json(args.out, config)
            return 0
        if args.command == "codex-record":
            write_codex_record(args.out, _spec_arg(args.spec))
            return 0
        if args.command == "windows-session":
            warning = windows_session_warning(_spec_arg(args.spec))
            if warning:
                print(warning, file=sys.stderr)
            return 0
        if args.command == "prompt":
            spec = _spec_arg(args.spec)
            sys.stdout.write(_launch_prompt(spec, args.provider, args.standalone == "1", args.tools_only))
            return 0
    except ToolsError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
