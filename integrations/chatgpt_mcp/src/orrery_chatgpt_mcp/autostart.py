"""Opt-in login service for a paired MCP adapter: `on`, `off` and `status`.

The service runs this file, which waits for the Dashboard and then becomes the
adapter (execve), so no supervisor process stays behind. Standard library only.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import socket
import subprocess
import sys
import time
from urllib.parse import urlsplit

ENTRIES = {"dot": "orrery_chatgpt_mcp.dot_server", "chatgpt": "orrery_chatgpt_mcp.bundled_server"}
MAC = sys.platform == "darwin"
PREFIX = "org.orrery.mcp."
MARK = "# ORRERY MCP autostart: "


def _write(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.{os.getpid()}")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(data)
    os.replace(temporary, path)


def _unit(state: Path) -> Path:
    folder = Path.home() / ("Library/LaunchAgents" if MAC else ".config/systemd/user")
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", state.name).strip("-") or "adapter"
    return folder / (PREFIX + name + (".plist" if MAC else ".service"))


def installed() -> dict[Path, Path]:
    """State directory -> unit, for units written by this command."""
    found = {}
    for path in sorted(_unit(Path("x")).parent.glob(PREFIX + "*")):
        try:
            if MAC:
                command, state = plistlib.loads(path.read_bytes())["ProgramArguments"][2:]
            else:
                mark, line = path.read_text().split("\n", 1)[0].split(MARK)
                command, state = "run", json.loads(line)
            if command == "run":
                found[Path(state)] = path
        except (OSError, ValueError, KeyError, TypeError, plistlib.InvalidFileException):
            continue
    return found


def _render(state: Path) -> bytes:
    args = [sys.executable, os.path.abspath(__file__), "run", str(state)]
    if any(ord(c) < 32 or ord(c) == 127 for c in "".join(args)):
        raise ValueError("control character in a path")
    # A setup that keeps failing stays cheap: systemd stops after 5 starts in
    # 10 minutes, and launchd, which has no such limit, waits 5 minutes each time.
    if MAC:
        log = str(state / "autostart.log")
        return plistlib.dumps({
            "Label": _unit(state).stem, "ProgramArguments": args, "RunAtLoad": True,
            "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 300,
            "StandardOutPath": log, "StandardErrorPath": log})
    quoted = ['"' + a.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"' for a in args]
    return (f"{MARK}{json.dumps(str(state))}\n[Unit]\nDescription=ORRERY MCP adapter\n"
            "StartLimitIntervalSec=600\nStartLimitBurst=5\n\n"
            f"[Service]\nExecStart=:{' '.join(quoted)}\nRestart=on-failure\nRestartSec=30\n"
            "KillSignal=SIGINT\nTimeoutStopSec=20\n\n[Install]\nWantedBy=default.target\n").encode()


def _call(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    done = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    if check and done.returncode:
        raise ValueError(f"{args[0]} failed: {done.stderr.strip()[:300]}")
    return done


def _state(unit: Path) -> str:
    """The service manager's own word: active/running, failed, inactive ..."""
    if MAC:
        done = _call("launchctl", "print", f"gui/{os.getuid()}/{unit.stem}", check=False)
        found = re.search(r"^\s*state = (.+)$", done.stdout, re.M)
        return found[1] if found else "not loaded"
    return _call("systemctl", "--user", "is-active", unit.name, check=False).stdout.strip() or "unknown"


def _start(unit: Path) -> None:
    if MAC:
        _call("launchctl", "bootstrap", f"gui/{os.getuid()}", str(unit))
    else:
        _call("systemctl", "--user", "daemon-reload")
        _call("systemctl", "--user", "enable", "--now", unit.name)


def _remove(state: Path, unit: Path) -> None:
    if MAC:
        _call("launchctl", "bootout", f"gui/{os.getuid()}/{unit.stem}", check=False)
        for _ in range(100):  # bootout returns before the job is gone
            if _state(unit) == "not loaded":
                break
            time.sleep(0.2)
        else:
            raise ValueError("launchd did not stop the job")
    else:
        _call("systemctl", "--user", "disable", "--now", unit.name)
        _call("systemctl", "--user", "reset-failed", unit.name, check=False)
    unit.unlink()
    for name in ("autostart.json", "autostart.log"):
        (state / name).unlink(missing_ok=True)
    if not MAC:
        _call("systemctl", "--user", "daemon-reload")


def _listening(port: int) -> bool:
    with socket.socket() as probe:
        probe.settimeout(1)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def _health(port: int) -> dict:
    """What the running adapter says about itself; {} when it hangs or is another program."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/healthz")
        reply = connection.getresponse()
        ours = reply.status == 200 and reply.getheader("Server", "").startswith("orrery-")
        return json.loads(reply.read()) if ours else {}
    except (OSError, ValueError, http.client.HTTPException):
        return {}
    finally:
        connection.close()


def _answers(port: int) -> bool:
    """The Dashboard serves what the adapter reads first. Other replies are the adapter's to judge."""
    for path in ("/api/version", "/api/agents?days=30"):
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            response.read()
            if response.status >= 500:
                return False
        except OSError:
            return False
        except http.client.HTTPException:
            return True
        finally:
            connection.close()
    return True


def _port(conf: dict) -> int:
    return int(conf["env"].get("ORRERY_MCP_PORT", "8792"))


def _stale(conf: dict, started: float) -> bool:
    """The checkout was updated after this service started."""
    return any(path.stat().st_mtime > started for folder in conf["env"]["PYTHONPATH"].split(os.pathsep)
               for path in Path(folder).rglob("*.py"))


def _env(conf: dict) -> dict[str, str]:
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("ORRERY_", "AGENTSTACK_", "PYTHON"))}
    return {**kept, **conf["env"], "ORRERY_MCP_AUTOSTART": "1"}


def run(state: Path) -> int:
    """Service entry. Exit 0 means: do not start again until the next login."""
    conf = json.loads((state / "autostart.json").read_text())
    dashboard = urlsplit(conf["env"].get("ORRERY_MCP_DASHBOARD_URL", "http://127.0.0.1:8770")).port or 80
    # At login the Dashboard may come later, or be too busy to answer. Waiting
    # here is cheap; a failed start costs one of systemd's 5, or 5 minutes on macOS.
    while not (up := _listening(dashboard)) or not _answers(dashboard):
        time.sleep(30 if up else 5)
    if _listening(_port(conf)):
        print(f"port {_port(conf)} is already in use; leaving the running server alone", flush=True)
        return 0
    os.utime(state / "autostart.json")  # `status` compares the code with this start.
    os.chdir(state)
    os.execve(sys.executable, [sys.executable, "-m", ENTRIES[conf["entry"]], "serve"], _env(conf))


def on(state: Path, entry: str) -> int:
    root = Path(__file__).resolve().parents[4]
    env = {k: v for k, v in os.environ.items() if k.startswith(("ORRERY_MCP_", "ORRERY_DOT_"))
           and k not in ("ORRERY_DOT_REEXEC", "ORRERY_DOT_RUNTIME_MANIFEST")}
    env.update(ORRERY_MCP_STATE_DIR=str(state), PYTHONPATH=os.pathsep.join(str(root / part) for part in (
        "integrations/chatgpt_mcp/src", "integrations/codex_app/src", "packages/agentstack_mail/src")))
    conf = {"entry": entry, "env": env, "home": os.environ.get("AGENTSTACK_HOME") or str(Path.home() / ".agentstack")}
    if subprocess.run([sys.executable, "-m", ENTRIES[entry], "check"], env=_env(conf), cwd=state,
                      stdout=subprocess.DEVNULL, timeout=90).returncode:
        raise ValueError("check failed; fix the setup above first")
    unit = _unit(state)
    if unit.exists():
        if installed().get(state) != unit:
            raise ValueError(f"{unit} belongs to something else")
        _remove(state, unit)
    if _listening(_port(conf)):
        raise ValueError(f"port {_port(conf)} is in use; stop the server you started by hand first")
    _write(state / "autostart.json", json.dumps(conf, indent=1).encode())
    unit.parent.mkdir(parents=True, exist_ok=True)
    _write(unit, _render(state))
    _start(unit)
    for _ in range(300):
        if _listening(_port(conf)):
            break
        time.sleep(0.2)
    return status()


def status() -> int:
    """One JSON object per service; non-zero when one is not running and answering."""
    healthy = True
    for state, unit in installed().items():
        try:
            saved = state / "autostart.json"
            conf = json.loads(saved.read_text())
            port, stale = _port(conf), _stale(conf, saved.stat().st_mtime)
        except (OSError, ValueError, KeyError):
            port, stale = 0, None
        listening = bool(port) and _listening(port)
        health, state_word = _health(port) if listening else {}, _state(unit)
        running = state_word in ("active", "running")
        ok = running and health.get("ok") is True
        healthy &= ok
        # Alive without its port open: `run` has not started the adapter yet.
        waiting = running and port > 0 and not listening
        print(json.dumps({"service": unit.stem, "state": state_word, "ok": ok, "waiting": waiting, "port": port,
                          "listening": listening, "read_only": health.get("read_only"),
                          "paused": health.get("paused"), "stale": stale, "state_dir": str(state)}, ensure_ascii=False))
    return 0 if healthy else 1


def uninstall(install_dir: Path, *, dry_run: bool) -> None:
    """Remove the services set up beside the installation being uninstalled."""
    for state, unit in installed().items():
        try:
            home = json.loads((state / "autostart.json").read_text())["home"]
        except (OSError, ValueError, KeyError):
            home = Path.home() / ".agentstack"
        if Path(home).resolve() == install_dir.resolve():
            print(f"{'DRY-RUN would remove' if dry_run else 'removing'}: {unit}")
            try:
                if not dry_run:
                    _remove(state, unit)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                print(f"warning: could not remove {unit}; remove it by hand ({exc})", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    cli = argparse.ArgumentParser(description="Start a paired ORRERY MCP adapter at login")
    cli.add_argument("cmd", choices=("on", "off", "status", "run"))
    cli.add_argument("target", nargs="?", help="on: dot (OpenAI dots, Meta Muse) or chatgpt")
    args = cli.parse_args(argv)
    try:
        if args.cmd == "status":
            return status()
        if args.cmd == "run":
            return run(Path(args.target))
        state = Path(os.environ.get("ORRERY_MCP_STATE_DIR") or Path.home() / ".config/orrery-mcp-readonly").resolve()
        if args.cmd == "off":
            if state not in installed():
                raise ValueError("no such service; set ORRERY_MCP_STATE_DIR to a state_dir from `status`")
            _remove(state, installed()[state])
            return 0
        if args.target not in ENTRIES or not state.is_dir():
            raise ValueError("run `pair` first, then `on dot` or `on chatgpt`")
        return on(state, args.target)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"orrery-mcp-autostart: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
