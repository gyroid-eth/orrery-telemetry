"""Read-only readiness check for Chrome DevTools MCP's default profile."""

import http.client
import json
import logging
import os
from pathlib import Path
import re
import subprocess

LOG = logging.getLogger(__name__)
_MAC_APPLICATIONS = Path("/Applications")
APPROVAL_REASON = ('Chrome requires approval for this debugging connection. '
                   'In Chrome, choose Allow when “Allow remote debugging?” appears.')

# A closed Windows loopback port can take ~2,075ms to report ConnectFailure.
# The HttpWebRequest timeout must outlast that verdict, or the probe reports a
# generic reply timeout for a port that is simply not listening.  The process
# budget then leaves room for PowerShell startup on top of the request itself.
_WINDOWS_REQUEST_TIMEOUT_MS = 4000
_WINDOWS_PROCESS_TIMEOUT_SECONDS = 8


_WINDOWS_CHECK = r"""
$ErrorActionPreference = 'Stop'
if (-not (Get-Process -Name chrome -ErrorAction SilentlyContinue)) {
    'stopped'
    return
}
$marker = Join-Path $env:LOCALAPPDATA 'Google\Chrome\User Data\DevToolsActivePort'
if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) {
    'debugging'
    return
}
$markerLines = @(Get-Content -LiteralPath $marker -TotalCount 2)
[int]$port = 0
if ($markerLines.Count -lt 1 -or -not [int]::TryParse($markerLines[0], [ref]$port) -or $port -lt 1 -or $port -gt 65535) {
    'debugging'
    return
}
$request = [Net.HttpWebRequest]::Create("http://127.0.0.1:$port/json/version")
$request.Proxy = $null
$request.AllowAutoRedirect = $false
$request.Timeout = __REQUEST_TIMEOUT_MS__
$request.ReadWriteTimeout = __REQUEST_TIMEOUT_MS__
$reply = $null
try {
    $reply = $request.GetResponse()
    $reader = [IO.StreamReader]::new($reply.GetResponseStream())
    $buffer = [char[]]::new(16385)
    $n = $reader.ReadBlock($buffer, 0, $buffer.Length)
    if ($n -le 0 -or $n -ge $buffer.Length) { 'unknown'; return }
    $version = ConvertFrom-Json (-join $buffer[0..($n - 1)])
    if ($version.Browser -is [string] -and $version.Browser -and
        $version.'Protocol-Version' -is [string] -and $version.'Protocol-Version') { 'ready' }
    else { 'unknown' }
} catch [Net.WebException] {
    $reply = $_.Exception.Response
    if ($_.Exception.Status -eq 'Timeout') { 'reply_timeout' }
    elseif ($_.Exception.Status -eq 'ConnectFailure') { 'debugging' }
    elseif ($reply -and [int]$reply.StatusCode -eq 404 -and
            $markerLines.Count -ge 2 -and $markerLines[1] -match '^/devtools/browser(?:/[^/\s]+)?$') { 'approval' }
    else { 'unknown' }
} catch {
    'unknown'
} finally { if ($reply) { $reply.Close() } }
""".replace("__REQUEST_TIMEOUT_MS__", str(_WINDOWS_REQUEST_TIMEOUT_MS))


def _windows_failure(reason, env=None):
    socket_state = "unknown"
    if env is not None:
        path = env.get("WSL_INTEROP")
        socket_state = ("present" if os.path.exists(path) else "missing") if path else "unset"
    LOG.warning("Windows Chrome check failed: %s (interop_socket=%s)", reason, socket_state)
    return "interop"


def _windows_state():
    # Only the WSL probe needs the POSIX anchor and its file locks.
    if __package__:
        from . import wsl_anchor
    else:
        import wsl_anchor

    powershell = wsl_anchor._powershell()
    if not powershell:
        return _windows_failure("powershell_not_found")
    previous = None
    for _ in range(2):
        try:
            env = wsl_anchor.interop_env()
        except wsl_anchor.InteropUnavailable:
            return _windows_failure("no_usable_interop_socket")
        except OSError:
            return _windows_failure("interop_socket_lookup_failed")
        path = env.get("WSL_INTEROP", "")
        if path == previous:
            break
        state = _windows_chrome_state(powershell, env)
        if state != "interop":
            return state
        wsl_anchor.invalidate_interop(path)
        previous = path
    return "interop"


def _windows_chrome_state(powershell, env):
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_CHECK],
            env=env, capture_output=True, text=True,
            timeout=_WINDOWS_PROCESS_TIMEOUT_SECONDS, check=True,
        )
    except subprocess.TimeoutExpired:
        return _windows_failure("powershell_timeout", env)
    except subprocess.CalledProcessError as error:
        return _windows_failure(f"powershell_nonzero_exit={error.returncode}", env)
    except (OSError, subprocess.SubprocessError, ValueError):
        return _windows_failure("powershell_start_failed", env)
    answer = result.stdout.strip()
    return answer if answer in {"stopped", "debugging", "ready", "approval", "reply_timeout"} else "unknown"


def _devtools_state(port, endpoint):
    # This HTTP endpoint does not request a debugging session. In Chromium's
    # approval-only mode it returns 404, even when Chrome's socket is open.
    probe = http.client.HTTPConnection("127.0.0.1", port, timeout=0.7)
    try:
        probe.request("GET", "/json/version")
        reply = probe.getresponse()
        if reply.status == 404 and re.fullmatch(rb"/devtools/browser(?:/[^/\s]+)?", endpoint):
            return "approval"
        if reply.status == 200:
            data = reply.read(16385)
            if len(data) <= 16384:
                version = json.loads(data)
                if isinstance(version, dict) and all(
                        isinstance(version.get(key), str) and version[key]
                        for key in ("Browser", "Protocol-Version")):
                    return "ready"
        return "unknown"
    except TimeoutError:
        return "reply_timeout"
    except ConnectionRefusedError:
        return "debugging"
    except (OSError, http.client.HTTPException, ValueError):
        return "unknown"
    finally:
        probe.close()


def _mac_state():
    try:
        chrome = subprocess.run(
            ["/usr/bin/pgrep", "-x", "Google Chrome"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if chrome.returncode == 1:
        try:
            applications = (_MAC_APPLICATIONS, Path.home() / "Applications")
            if not any((directory / "Google Chrome.app").is_dir() for directory in applications):
                return "not_found"
        except (OSError, RuntimeError):
            # Chrome is stopped even when its installation cannot be checked.
            pass
        return "stopped"
    if chrome.returncode != 0:
        return "unknown"
    marker = Path.home() / "Library/Application Support/Google/Chrome/DevToolsActivePort"
    try:
        with marker.open("rb") as source:
            raw_port = source.readline(16).strip()
            endpoint = source.readline(256).strip()
    except FileNotFoundError:
        return "debugging"
    except PermissionError:
        return "permission"
    except OSError:
        return "unknown"
    if not raw_port.isdigit() or not 1 <= (port := int(raw_port)) <= 65535:
        return "debugging"
    return _devtools_state(port, endpoint)


def personal_browser_reason(*, wsl):
    state = _windows_state() if wsl else _mac_state()
    host = "Windows" if wsl else "this Mac"
    setup = "Open chrome://inspect/#remote-debugging in Chrome and enable remote debugging."
    return {
        "stopped": f"Chrome is not running on {host}. Start Google Chrome, then enable remote debugging in chrome://inspect/#remote-debugging.",
        "not_found": ("Google Chrome was not found in the usual Applications folders. Install Google Chrome "
                      f"or open it if installed elsewhere. {setup}"),
        "debugging": f"Chrome's remote debugging is unavailable on {host}. {setup}",
        "approval": APPROVAL_REASON,
        "reply_timeout": f"Chrome's DevTools did not respond in time on {host}. Try again with Chrome open.",
        "permission": "ORRERY cannot read Chrome's debugging status. Allow access to Chrome's data in macOS Privacy & Security.",
        "interop": f"ORRERY cannot check Windows Chrome from WSL. Check Windows interop. {setup}",
        "unknown": f"ORRERY could not check Chrome on {host}. {setup}",
    }.get(state, ""), state in {"stopped", "not_found", "debugging", "reply_timeout"}
