"""Codex speed evidence shared by the picker, preview and cold-launch helpers.

The native catalog stays authoritative for model and effort selection. Only
an explicit picker refresh may ask app-server for current speed metadata.
"""
from __future__ import annotations

from functools import cache
import hashlib
import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib

if __package__:
    from . import codex_models as models
else:
    import codex_models as models


_TIERS = {"standard": "default", "fast": "priority"}
_LIVE_FAST_MIN_VERSION = (0, 175, 0)
_REFRESH_LOCK = threading.Lock()
_IN_FLIGHT: tuple[tuple, threading.Event] | None = None
_REFRESH_SECONDS = 8
_UNAVAILABLE = "speed_catalog_unavailable"
_STALE = "speed_catalog_stale"


def _home() -> Path:
    home = Path(os.environ.get("CODEX_HOME", "").strip() or "~/.codex").expanduser()
    if not home.is_absolute():
        raise ValueError("invalid Codex home")
    return home


def _read_settings(path: Path) -> dict:
    # build-home follows links for these two settings files. Keep the regular
    # file and size checks, and never follow a replacement link at open time.
    return tomllib.loads(models.read_metadata(path.resolve(strict=True)).decode())


def _preference() -> tuple[bool, str | None]:
    """Return Fast availability and the saved speed. Only an unset value falls back to the model."""
    try:
        try:
            config = _read_settings(_home() / "config.toml")
        except FileNotFoundError:
            config = {}
        overlay = os.environ.get("AGENTSTACK_CODEX_CHILD_CONFIG_OVERLAY", "")
        extra = {}
        if overlay.strip():
            try:
                extra = _read_settings(Path(overlay))
            except (OSError, ValueError, RuntimeError):
                pass  # build-home ignores an unreadable overlay and keeps the base.
        features = {**config.get("features", {}), **extra.get("features", {})}
        if features.get("fast_mode") is False:
            return False, ""
        tier = extra.get("service_tier", config.get("service_tier"))
        if tier is None:
            return True, None
        if tier in ("fast", "priority"):
            return True, "fast"
        return True, "standard" if tier == "default" else ""
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        return True, ""


def _location(launcher, catalog) -> tuple[Path, str, tuple]:
    runtime = Path(os.environ.get("AGENTSTACK_RUNTIME_DIR") or "~/.agentstack/runtime").expanduser()
    if not runtime.is_absolute():
        raise ValueError("invalid runtime directory")
    path = runtime / "codex-speeds.json"
    snapshot = catalog.snapshot
    cli = (os.path.realpath(_home()), launcher.binary, models._file_identity(launcher.binary), launcher.version)
    # The CLI may update fetched_at during a query. Join by target, but only
    # trust saved speed data for the exact catalog revision we observed.
    target = (path, cli, snapshot.scope if snapshot else None)
    source = (*cli, (snapshot.scope, snapshot.timestamp) if snapshot else None)
    return path, hashlib.sha256(repr(source).encode()).hexdigest(), target


def _evidence(launcher, catalog) -> tuple[dict[str, str], str]:
    snapshot = catalog.snapshot
    if not launcher.binary:
        return {}, _UNAVAILABLE
    if (snapshot and snapshot.fresh and snapshot.speed_defaults is not None
            and snapshot.client_version in (None, launcher.version)):
        return snapshot.speed_defaults, ""
    try:
        path, source, _ = _location(launcher, catalog)
        data = json.loads(models.read_metadata(path))
        if isinstance(data, dict) and data.get("source") == source:
            defaults, fetched = data.get("defaults"), data.get("fetched")
            if (isinstance(defaults, dict) and len(defaults) <= models.MAX_MODELS
                    and all(models.is_model_id(k) and v in ("", "fast", "standard") for k, v in defaults.items())
                    and type(fetched) in (int, float)):
                age = time.time() - fetched
                if 0 <= age <= models.CACHE_TTL_SECONDS:
                    return defaults, ""
                if age > models.CACHE_TTL_SECONDS:
                    return {}, _STALE
    except (OSError, ValueError, RuntimeError, OverflowError):
        pass
    return {}, _STALE if snapshot and not snapshot.fresh else _UNAVAILABLE


class LiveCatalogs:
    """One read of the model list and Fast setting per roster. Never probe the CLI while polling."""

    def __init__(self):
        self.catalog = cache(self._load)
        self.enabled = cache(lambda: _preference()[0])

    @staticmethod
    def _load():
        try:
            return models.resolve_catalog(launcher=models.LauncherPolicy())
        except Exception:
            return models.ModelCatalog((), "unavailable", {})

    def supported(self, model, cli_version):
        """Check the running CLI and the shared catalog writer independently."""
        if not isinstance(cli_version, str) or not cli_version.isascii():
            return False
        version = models._parse_version(b"codex-cli " + cli_version.encode())
        catalog = self.catalog()
        snapshot = catalog.snapshot
        return bool(version and version >= _LIVE_FAST_MIN_VERSION and snapshot and snapshot.fresh
                    and snapshot.client_version and snapshot.client_version >= _LIVE_FAST_MIN_VERSION
                    and model in catalog.models
                    and model in (snapshot.speed_defaults or {}) and self.enabled())


def picker_fields(launcher, catalog) -> dict:
    choices, _ = _evidence(launcher, catalog)
    enabled, saved = _preference() if choices else (False, "")
    return {
        "model_speeds": {model: list(_TIERS) if enabled and model in choices else []
                         for model in catalog.models},
        "model_speed_defaults": {
            model: (saved if saved is not None else choices[model]) if enabled and model in choices else ""
            for model in catalog.models},
    }


def validate(launcher, catalog, model: str, speed: object) -> str:
    if not isinstance(speed, str) or speed not in _TIERS:
        return "invalid_speed"
    choices, error = _evidence(launcher, catalog)
    if error:
        return error
    if model not in catalog.models or model not in choices or not _preference()[0]:
        return "speed_not_declared"
    return ""


def _list_models(process) -> dict[str, str]:
    """One deadline and byte budget for initialization, notifications and all pages."""
    deadline = time.monotonic() + _REFRESH_SECONDS
    pending = bytearray()
    budget = models.MAX_BYTES
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        os.set_blocking(process.stdin.fileno(), False)

        def request(method, params, request_id=None):
            nonlocal budget
            message = {"method": method, "params": params}
            if request_id is not None:
                message["id"] = request_id
            encoded = (json.dumps(message) + "\n").encode()
            if os.write(process.stdin.fileno(), encoded) != len(encoded):
                raise OSError("incomplete request")
            if request_id is None:
                return
            while time.monotonic() < deadline:
                if b"\n" not in pending:
                    if not selector.select(max(0, deadline - time.monotonic())):
                        break
                    block = os.read(process.stdout.fileno(), 65536)
                    budget -= len(block)
                    if not block or budget < 0:
                        break
                    pending.extend(block)
                    continue
                line, _, pending[:] = pending.partition(b"\n")
                response = json.loads(line)
                if isinstance(response, dict) and response.get("id") == request_id:
                    if "error" in response or not isinstance(response.get("result"), dict):
                        raise ValueError("invalid app-server response")
                    return response["result"]
            raise TimeoutError("model list unavailable")

        request("initialize", {"clientInfo": {"name": "orrery-catalog", "version": "1.0.0"}}, 1)
        request("initialized", {})
        params = {"includeHidden": False, "limit": 100}
        seen, cursors, defaults = set(), set(), {}
        count = 0
        for number in range(2, 6):
            page = request("model/list", params, number)
            rows = page.get("data")
            if not isinstance(rows, list) or count + len(rows) > models.MAX_MODELS:
                raise ValueError("invalid model page")
            count += len(rows)
            for row in rows:
                if not isinstance(row, dict) or type(row.get("hidden")) is not bool:
                    raise ValueError("invalid model row")
                model = row.get("model")
                if not models.is_model_id(model):
                    continue
                if model in seen:
                    raise ValueError("duplicate model")
                seen.add(model)
                speed = models.speed_default(row.get("serviceTiers"), row.get("defaultServiceTier"))
                if not row["hidden"] and speed is not None:
                    defaults[model] = speed
            cursor = page.get("nextCursor")
            if cursor is None and count:
                return defaults
            if not isinstance(cursor, str) or not cursor or len(cursor) > 4096 or cursor in cursors:
                raise ValueError("invalid model cursor")
            cursors.add(cursor)
            params["cursor"] = cursor
    raise ValueError("too many model pages")


def _query(binary: str) -> dict[str, str]:
    # Match the Codex launcher's `env -u OPENAI_API_KEY` without changing the dashboard.
    env = os.environ.copy()
    env.pop("OPENAI_API_KEY", None)
    process = subprocess.Popen(
        [binary, "app-server", "--stdio"], cwd=Path.home(), env=env, start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
    try:
        return _list_models(process)
    finally:
        process.stdin.close()
        process.stdout.close()
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait(timeout=1)


def refresh() -> None:
    """Share an overlapping query, including failure. Later requests can retry."""
    global _IN_FLIGHT
    if os.name != "posix":
        return
    while True:
        with _REFRESH_LOCK:
            launcher = models.resolve_launcher()
            if not launcher.binary or not launcher.version:
                return
            catalog = models.resolve_catalog(launcher=launcher)
            if not catalog.models or not _evidence(launcher, catalog)[1]:
                return
            try:
                path, source, target = _location(launcher, catalog)
            except (OSError, ValueError, RuntimeError, OverflowError):
                return
            if _IN_FLIGHT is None:
                done = threading.Event()
                _IN_FLIGHT = target, done
                break
            active, done = _IN_FLIGHT
        done.wait()
        if active == target:
            return
        # A different target uses the same writer. Recheck it after the wait.
    try:
        temporary = None
        try:
            defaults = _query(launcher.binary)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"source": source, "fetched": time.time(), "defaults": defaults}, stream)
            os.replace(temporary, path)
        except (OSError, ValueError, RuntimeError, OverflowError, subprocess.SubprocessError):
            # No partial or expired speed data. The existing model picker still works.
            return
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
    finally:
        with _REFRESH_LOCK:
            _IN_FLIGHT = None
            done.set()


def main(model: str, speed: str) -> int:
    launcher = models.resolve_launcher()
    catalog = models.resolve_catalog(launcher=launcher)
    error = validate(launcher, catalog, model, speed)
    if error:
        print(f"[launch-failure] code={error} cli=Codex", file=sys.stderr)
        return 1
    print(_TIERS[speed])
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
