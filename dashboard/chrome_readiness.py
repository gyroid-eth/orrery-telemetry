"""Resolve and probe stable desktop browsers for Chrome DevTools MCP."""

import http.client
import json
import logging
import os
from pathlib import Path, PureWindowsPath
import re
import runpy
import subprocess

LOG = logging.getLogger(__name__)
_MAC_APPLICATIONS = Path("/Applications")
APPROVAL_REASON = ('Chrome requires approval for this debugging connection. '
                   'In Chrome, choose Allow when “Allow remote debugging?” appears.')

# Mac application names are also the executable and process names. Windows
# registry and filesystem discovery use the Windows user's environment.
PERSONAL_BROWSERS = {
    "chrome": ("Google Chrome", "Google/Chrome", "chrome", r"Google\Chrome", "chrome"),
    "brave": ("Brave Browser", "BraveSoftware/Brave-Browser", "brave", r"BraveSoftware\Brave-Browser", "brave"),
    "edge": ("Microsoft Edge", "Microsoft Edge", "msedge", r"Microsoft\Edge", "edge"),
}
# Release advertisement follows real attach verification. Keep the Windows
# transport for all entries so it can be exercised on an isolated WSL host.
_VERIFIED_WINDOWS_BROWSERS = ("chrome",)


def verified_browser_choices(*, wsl):
    ids = _VERIFIED_WINDOWS_BROWSERS if wsl else PERSONAL_BROWSERS
    return [{"id": key, "label": PERSONAL_BROWSERS[key][0]} for key in ids]


# A closed Windows loopback port can take ~2,075ms to report ConnectFailure.
# The HttpWebRequest timeout must outlast that verdict, or the probe reports a
# generic reply timeout for a port that is simply not listening.  The process
# budget then leaves room for PowerShell startup on top of the request itself.
_WINDOWS_REQUEST_TIMEOUT_MS = 4000
_WINDOWS_PROCESS_TIMEOUT_SECONDS = 8


_WINDOWS_CHECK = r"""
$ErrorActionPreference = 'Stop'
if (-not (Get-Process -Name '__PROCESS__' -ErrorAction SilentlyContinue)) {
    __STOPPED__
    return
}
$marker = Join-Path $env:LOCALAPPDATA '__DATA_ROOT__\User Data\DevToolsActivePort'
try {
    if (-not (Test-Path -LiteralPath $marker -PathType Leaf)) { 'debugging'; return }
    $markerLines = @(Get-Content -LiteralPath $marker -TotalCount 2)
} catch [System.Management.Automation.ItemNotFoundException] {
    'debugging'; return
} catch [System.UnauthorizedAccessException] {
    'permission'; return
}
__CHECK_MARKER__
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

_WINDOWS_STOPPED = r"""
$exeName = '__PROCESS__.exe'
$suffix = '__DATA_ROOT__\Application\' + $exeName
$paths = foreach ($root in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, $env:ProgramW6432, $env:LOCALAPPDATA)) {
    if ($root) { Join-Path $root $suffix }
}
$appPaths = 'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\' + $exeName
foreach ($hive in @('HKCU:', 'HKLM:')) {
    $key = Get-Item -LiteralPath "$hive\$appPaths" -ErrorAction SilentlyContinue
    if ($key) {
        $candidate = $key.GetValue('')
        if ($candidate -and $candidate.EndsWith("\$suffix", [StringComparison]::OrdinalIgnoreCase)) {
            $paths += $candidate
        }
    }
}
if ($paths | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf }) { 'stopped' }
else { 'not_found' }
"""

_WINDOWS_MARKER_CHECK = r"""
if ($markerLines.Count -lt 2 -or $markerLines[1] -notmatch '^/devtools/browser(?:/[^/\s]+)?$') {
    'debugging'; return
}
"""


def _windows_script(browser):
    process, data = PERSONAL_BROWSERS[browser or "chrome"][2:4]
    return (_WINDOWS_CHECK.replace("__STOPPED__", _WINDOWS_STOPPED if browser else "'stopped'")
            .replace("__CHECK_MARKER__", _WINDOWS_MARKER_CHECK if browser else "")
            .replace("__PROCESS__", process).replace("__DATA_ROOT__", data))


def _windows_anchor():
    if __package__:
        from . import wsl_anchor
        return vars(wsl_anchor)
    try:
        import wsl_anchor
    except ModuleNotFoundError as error:
        if error.name != "wsl_anchor":
            raise
        return runpy.run_path(str(Path(__file__).with_name("wsl_anchor.py")))
    return vars(wsl_anchor)


def _windows_failure(reason, env=None):
    socket_state = "unknown"
    if env is not None:
        path = env.get("WSL_INTEROP")
        socket_state = ("present" if os.path.exists(path) else "missing") if path else "unset"
    LOG.warning("Windows Chrome check failed: %s (interop_socket=%s)", reason, socket_state)
    return "interop"


def _windows_state(browser=None):
    # Only the WSL probe needs the POSIX anchor and its file locks.
    anchor = _windows_anchor()
    powershell = anchor["_powershell"]()
    if not powershell:
        return _windows_failure("powershell_not_found")
    previous = None
    for _ in range(2):
        try:
            env = anchor["interop_env"](interactive=True)
        except anchor["InteropUnavailable"]:
            return _windows_failure("no_usable_interop_socket")
        except OSError:
            return _windows_failure("interop_socket_lookup_failed")
        path = env.get("WSL_INTEROP", "")
        if path == previous:
            break
        state = (_windows_chrome_state(powershell, env, browser) if browser
                 else _windows_chrome_state(powershell, env))
        if state != "interop":
            return state
        anchor["invalidate_interop"](path)
        previous = path
    return "interop"


def _windows_chrome_state(powershell, env, browser=None):
    try:
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", _windows_script(browser)],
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
    return answer if answer in {"stopped", "not_found", "debugging", "ready", "approval",
                                "permission", "reply_timeout"} else "unknown"


def personal_browser_directory(browser, *, wsl):
    """Return the registry root in the host OS syntax used by its Node runtime."""
    if not wsl:
        return str(Path.home() / "Library/Application Support" / PERSONAL_BROWSERS[browser][1])
    anchor = _windows_anchor()
    powershell = anchor["_powershell"]()
    if not powershell:
        raise ValueError("Windows interop is unavailable for My Browser.")
    try:
        env = anchor["interop_env"](interactive=True)
        result = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", "$env:LOCALAPPDATA"],
            env=env, capture_output=True, text=True, timeout=4, check=True,
        )
        root = result.stdout.strip()
        if not re.fullmatch(r"[A-Za-z]:\\[^\x00-\x1f]+", root):
            raise ValueError("Windows did not report a local browser data directory.")
        return str(PureWindowsPath(root) / PERSONAL_BROWSERS[browser][3] / "User Data")
    except (anchor["InteropUnavailable"], OSError, subprocess.SubprocessError) as error:
        raise ValueError("Windows interop could not resolve the My Browser data directory.") from error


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


def _mac_state(browser=None):
    app, data = PERSONAL_BROWSERS[browser or "chrome"][:2]
    try:
        chrome = subprocess.run(
            ["/usr/bin/pgrep", "-x", app],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if chrome.returncode == 1:
        try:
            applications = (_MAC_APPLICATIONS, Path.home() / "Applications")
            for directory in applications:
                executable = directory / f"{app}.app" / "Contents/MacOS" / app
                if executable.is_file() and os.access(executable, os.X_OK):
                    return "stopped"
            return "not_found"
        except (OSError, RuntimeError):
            # Chrome is stopped even when its installation cannot be checked.
            pass
        return "stopped"
    if chrome.returncode != 0:
        return "unknown"
    marker = Path.home() / "Library/Application Support" / data / "DevToolsActivePort"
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
    if browser and not re.fullmatch(rb"/devtools/browser(?:/[^/\s]+)?", endpoint):
        return "debugging"
    return _devtools_state(port, endpoint)


def personal_browser_reason(*, wsl):
    state = _windows_state() if wsl else _mac_state()
    return legacy_chrome_reason(state, wsl=wsl)


def legacy_chrome_reason(state, *, wsl):
    """Render the API 71 Chrome result from a raw or managed probe state."""
    state = {"absent": "not_found", "timeout": "reply_timeout"}.get(state, state)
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


def personal_browser_status(browser, *, wsl):
    """Report readiness without requesting CDP access or exposing the marker."""
    app, _, _, _, scheme = PERSONAL_BROWSERS[browser]
    host = "Windows" if wsl else "this Mac"
    state = _windows_state(browser) if wsl else _mac_state(browser)
    state = {"not_found": "absent", "reply_timeout": "timeout"}.get(state, state)
    setup = f"Open {scheme}://inspect/#remote-debugging in {app} and enable remote debugging."
    reasons = {
        "absent": f"{app} was not found in the usual locations on {host}. Install or open {app}. {setup}",
        "stopped": f"Start {app} on {host}. {setup}",
        "debugging": f"Remote debugging is unavailable in {app} on {host}. {setup}",
        "approval": f"Choose Allow in {app} when it asks to allow remote debugging.",
        "permission": f"ORRERY cannot read {app}'s debugging status. Check OS access to the browser data.",
        "interop": f"ORRERY cannot check {app} on Windows. Check WSL interop.",
        "timeout": f"{app}'s DevTools did not respond on {host}. Try again with the browser open.",
        "unknown": f"ORRERY could not check {app} on {host}. {setup}",
        "ready": "",
    }
    return {"state": state, "reason": reasons[state], "unavailable": state not in {"ready", "approval"}}
