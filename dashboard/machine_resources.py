"""Low-cost host pressure and local Chromium process observation."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import lru_cache
import hashlib
import logging
import math
import os
from pathlib import Path
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from xml.parsers.expat import ExpatError

try:
    from dashboard import agent_process
except ModuleNotFoundError:
    import agent_process


GET_PATH = "/api/machine-resources"
CLOSE_PATH = GET_PATH + "/browsers/close"
SUPPORTED = sys.platform in {"darwin", "linux"}
POLL_SECONDS = 10
CACHE_SECONDS = 4.5
SATURATION_SECONDS = 60
RECOVERY_SECONDS = 5 * 60
GIB = 1024 ** 3
_BROWSER_NAMES = frozenset({
    "chrome", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "google chrome", "google chrome for testing", "chrome-headless-shell", "headless_shell",
})
_AUTOMATION_SWITCHES = {"--remote-debugging-port", "--remote-debugging-pipe", "--enable-automation"}


def _command(args, *, timeout=3):
    try:
        return subprocess.run(args, capture_output=True, text=True, check=True,
                              errors="replace", timeout=timeout,
                              env=dict(os.environ, LC_ALL="C")).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _linux_memory(text):
    metrics = {key: int(value) * 1024 for key, value in
               re.findall(r"^(MemAvailable|MemTotal):\s+(\d+)\s+kB$", text, re.M)}
    return metrics.get("MemAvailable"), metrics.get("MemTotal")


def _mac_memory(text):
    page_size = re.search(r"page size of (\d+) bytes", text)
    counts = {key: int(value) for key, value in
              re.findall(r"^Pages (free|inactive|speculative):\s+(\d+)\.", text, re.M)}
    if page_size and len(counts) == 3:
        return int(page_size[1]) * sum(counts.values())
    return None


@lru_cache(maxsize=1)
def _mac_memory_total():
    value = _command(["/usr/sbin/sysctl", "-n", "hw.memsize"]).strip()
    return int(value) if value.isdigit() else None


def _memory():
    if sys.platform == "darwin":
        return _mac_memory(_command(["/usr/bin/vm_stat"])), _mac_memory_total()
    try:
        return _linux_memory(Path("/proc/meminfo").read_text())
    except OSError:
        return None, None


def _mac_gpu_readings():
    text = _command(["/usr/sbin/ioreg", "-a", "-r", "-d", "1", "-c", "IOAccelerator"], timeout=1)
    try:
        devices = plistlib.loads(text.encode("utf-8"))
    except (ValueError, ExpatError):
        return []
    if not isinstance(devices, list):
        return []
    statistics = (device.get("PerformanceStatistics") for device in devices if isinstance(device, dict))
    return [stats.get("Device Utilization %") for stats in statistics if isinstance(stats, dict)]


def _gpu_utilization():
    if sys.platform == "darwin":
        readings = _mac_gpu_readings()
    elif sys.platform == "linux":
        executable = shutil.which("nvidia-smi") or shutil.which("/usr/lib/wsl/lib/nvidia-smi")
        if not executable:
            return None
        text = _command([executable, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"], timeout=1)
        readings = [int(value) for value in re.findall(r"^[ \t]*([0-9]{1,3})[ \t]*\r?$", text, re.M)]
    else:
        return None
    return max((value for value in readings if type(value) is int and 0 <= value <= 100), default=None)


def _tmp_in_memory():
    if sys.platform != "linux":
        return False
    try:
        mounts = Path("/proc/mounts").read_text(errors="replace").splitlines()
    except OSError:
        return False
    for line in reversed(mounts):
        fields = line.split(maxsplit=3)
        if len(fields) >= 3 and fields[1] == "/tmp":
            return fields[2] == "tmpfs"
    return False


def pressure():
    cores = os.cpu_count()
    try:
        load = os.getloadavg()[0]
    except OSError:
        load = None
    available, total = _memory()
    try:
        disk = shutil.disk_usage("/tmp")
        tmp_free, tmp_total = disk.free, disk.total
    except OSError:
        tmp_free, tmp_total = None, None
    values = dict(cores=cores, load1=load, load_per_core=load / cores if cores and load is not None else None,
                  memory_available_bytes=available, memory_total_bytes=total,
                  tmp_free_bytes=tmp_free, tmp_total_bytes=tmp_total, tmp_in_memory=_tmp_in_memory())
    gpu = _gpu_utilization()
    if gpu is not None:
        values["gpu_utilization_percent"] = gpu
    return values


def pressure_reasons(values):
    load = values["load_per_core"]
    memory, total = values["memory_available_bytes"], values["memory_total_bytes"]
    tmp, tmp_total = values["tmp_free_bytes"], values["tmp_total_bytes"]
    return [reason for reason, active in (
        ("load", load is not None and load >= 1.5),
        ("memory", memory is not None and total and memory < total * 0.05),
        ("tmp", tmp is not None and tmp_total and tmp < min(GIB, tmp_total * 0.05)),
    ) if active]


@dataclass(frozen=True)
class Process:
    pid: int
    parent: int
    uid: int
    cpu_percent: float
    rss_bytes: int
    started: str
    executable: str
    age_seconds: int | None = None


def _age_seconds(elapsed):
    days, _, clock = elapsed.rpartition("-")
    seconds = 0
    try:
        for unit in clock.split(":"):
            seconds = seconds * 60 + int(unit)
        return int(days or 0) * 86400 + seconds
    except ValueError:
        return None


def processes(pid=None):
    """Read metadata in one ps call. Read exact argv only for browser candidates."""
    selector = ["-axww"] if pid is None else ["-ww", "-p", str(pid)]
    output = _command(["ps", *selector, "-o", "pid=,ppid=,uid=,pcpu=,rss=,etime=,lstart=,comm="])
    rows = {}
    for line in output.splitlines():
        fields = line.split(None, 11)
        if len(fields) != 12:
            continue
        try:
            process_id, parent, uid = map(int, fields[:3])
            cpu, rss = float(fields[3]), int(fields[4])
        except ValueError:
            continue
        if math.isfinite(cpu):
            rows[process_id] = Process(process_id, parent, uid, cpu, rss * 1024,
                                       " ".join(fields[6:11]), fields[11], _age_seconds(fields[5]))
    return rows if rows else None


@dataclass(frozen=True)
class Agent:
    name: str
    agent_id: int | None
    pid: int | None
    started: str | None = None


@dataclass(frozen=True)
class Browser:
    id: str
    process: Process
    kind: str


@dataclass(frozen=True)
class ObservedBrowser:
    browser: Browser
    owner: Agent | None
    ancestor: Agent | None
    signalled: bool = False


def _browser(process):
    name = os.path.basename(process.executable).lower()
    if name not in _BROWSER_NAMES and name != "chrome-headless":  # Linux comm can be truncated
        return None
    args = agent_process.argv(process.pid)
    if not args or os.path.basename(args[0]).lower() not in _BROWSER_NAMES:
        return None
    switches = {}
    for index, arg in enumerate(args[1:], 1):
        if arg == "--":
            break
        if arg.startswith("--"):
            key, equals, value = arg.partition("=")
            switches[key] = value if equals else args[index + 1] if index + 1 < len(args) else ""
    if "--type" in switches:
        return None
    executable = os.path.basename(args[0]).lower()
    headless = ("--headless" in switches and switches["--headless"] != "false"
                or executable in {"chrome-headless-shell", "headless_shell"})
    if not headless and not switches.keys() & _AUTOMATION_SWITCHES:
        return None
    # Include argv and birth in the opaque ID. Only the hash is published.
    identity = (str(process.pid), str(process.uid), process.started, process.executable, *args)
    browser_id = hashlib.sha256(b"\0".join(os.fsencode(value) for value in identity)).hexdigest()
    return Browser(browser_id, process, "headless" if headless else "automation")


def _ancestor(pid, rows, roots):
    seen = set()
    while pid in rows and pid not in seen:
        row = rows[pid]
        if row.uid != os.getuid():
            break
        if pid in roots:
            return roots[pid]
        seen.add(pid)
        pid = row.parent
    return None


def _worktree_owner(pid, root, agents):
    cwd = agent_process.cwd(pid)
    if not cwd or not os.path.isabs(cwd):
        return None
    try:
        parts = Path(cwd).resolve().relative_to(Path(root).resolve()).parts
    except (OSError, ValueError, RuntimeError):
        return None
    if not parts or not re.fullmatch(r"[A-Za-z0-9_.-]+", parts[0]):
        return None
    name = parts[0]
    return agents.get(name) or Agent(name, None, None)


def _is_browser_reaper(pid):
    if pid == 1:
        return True
    if sys.platform != "linux" or pid < 1:
        return False
    # PR_GET_CHILD_SUBREAPER only queries the caller. systemd's user
    # manager sets the flag at startup.
    try:
        status = Path(f"/proc/{pid}/status").read_text(errors="replace")
    except OSError:
        return False
    fields = dict(line.split(":", 1) for line in status.splitlines() if ":" in line)
    uid = str(os.getuid())
    if fields.get("Name", "").strip() != "systemd" or fields.get("Uid", "").split()[:2] != [uid, uid]:
        return False
    args = agent_process.argv(pid)
    return bool(args and os.path.basename(args[0]) == "systemd" and "--user" in args[1:])


class Monitor:
    def __init__(self, agents, start_token, owner_absent, worktree_root):
        self.agents = agents
        self.start_token = start_token
        self.owner_absent = owner_absent
        self.worktree_root = worktree_root
        self.lock = threading.Lock()
        self.sampled_at = float("-inf")
        self.payload = None
        self.observed = {}
        self.rows = self.roots = {}
        self.roster = {}, None
        self.pressure_since = self.healthy_since = self.previous_tick = None

    def _sample(self):
        values = pressure()
        reasons = pressure_reasons(values)
        rows = processes()
        browsers = None if rows is None else []
        self.rows, self.roots = rows or {}, {}
        self.roster = {}, None
        if rows is not None:
            # Keep launch evidence if argv is temporarily unreadable, until the process exits.
            self.observed = {pid: prior for pid, prior in self.observed.items()
                             if pid in rows and rows[pid].started == prior.browser.process.started}
            candidates = [browser for row in rows.values() if row.uid == os.getuid()
                          and (browser := _browser(row))]
            if candidates or reasons:
                self.roster = self.agents(rows)
            agents, sessions = self.roster
            roots = {agent.pid: agent for agent in agents.values() if agent.pid}
            self.roots = roots.copy()
            for browser in candidates:
                row = browser.process
                prior = self.observed.get(row.pid)
                if prior and prior.browser.id != browser.id:
                    prior = None
                ancestor = _ancestor(row.parent, rows, roots) or (prior.ancestor if prior else None)
                owner = ancestor
                if owner is None:
                    owner = _worktree_owner(row.pid, self.worktree_root(), agents)
                    previous = prior.owner if prior else None
                    # Retain a known provider PID when the roster no longer supplies it.
                    if previous and (owner is None or (owner.name == previous.name and owner.pid is None)):
                        owner = previous
                signalled = prior is not None and prior.signalled
                self.observed[row.pid] = ObservedBrowser(browser, owner, ancestor, signalled)
                if owner:
                    self.roots[row.pid] = owner
                same_owner = owner and (owner.agent_id is None or (
                    owner.name in agents and agents[owner.name].agent_id == owner.agent_id))
                active = owner.name in sessions if same_owner and sessions is not None else None
                original = rows.get(owner.pid) if owner else None
                if original and original.started == owner.started:
                    active = True
                # Closing requires an observed launch under a registered agent.
                can_close = (not signalled and ancestor is not None and ancestor.agent_id is not None
                             and active is False and _is_browser_reaper(row.parent))
                browsers.append(dict(id=browser.id, pid=row.pid, kind=browser.kind,
                                     agent=owner.name if owner else None, owner_active=active,
                                     age_seconds=row.age_seconds, cpu_percent=row.cpu_percent, rss_bytes=row.rss_bytes,
                                     can_close=can_close))
            browsers.sort(key=lambda row: (-row["cpu_percent"], row["pid"]))
        return dict(ok=True, ts=time.time(), pressure=values, saturation_reasons=reasons, browsers=browsers)

    def _refresh(self):
        if time.monotonic() - self.sampled_at >= CACHE_SECONDS:
            self.payload = self._sample()
            self.sampled_at = time.monotonic()
        return self.payload

    def snapshot(self):
        cached = self.payload
        if not self.lock.acquire(blocking=cached is None):
            return cached
        try:
            return self._refresh()
        finally:
            self.lock.release()

    def close(self, browser_id):
        with self.lock:
            self.sampled_at = float("-inf")
            payload = self._sample()
            browser = next((row for row in payload["browsers"] or [] if row["id"] == browser_id), None)
            if payload["browsers"] is None:
                return 503, "processes_unavailable"
            if browser is None:
                return 404, "browser_not_found"
            pid = browser["pid"]
            observed = self.observed[pid]
            ancestor = observed.ancestor
            if not browser["can_close"] or ancestor is None or not self.owner_absent(ancestor.name):
                return 409, "browser_not_closable"
            try:
                self._terminate(self.rows[pid], browser_id)
            except ProcessLookupError:
                return 404, "browser_not_found"
            except ValueError:
                return 409, "browser_changed"
            except OSError:
                return 503, "signal_unavailable"
            self.observed[pid] = replace(observed, signalled=True)
            return 200, None

    def _terminate(self, expected, browser_id):
        pid = expected.pid
        linux = sys.platform == "linux"
        if linux and not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            raise OSError("PID handles are unavailable")
        fd = os.pidfd_open(pid) if linux else None
        try:
            current = (processes(pid) or {}).get(pid)
            if current is None or current.uid != os.getuid() or not _is_browser_reaper(current.parent):
                raise ValueError("Browser adoption changed")
            browser = _browser(current)
            birth = " ".join((self.start_token(pid) or "").split())
            if not browser or browser.id != browser_id or birth != expected.started:
                raise ValueError("Browser identity changed")
            if fd is None:
                os.kill(pid, signal.SIGTERM)
            else:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            if fd is not None:
                os.close(fd)

    def _heavy_processes(self):
        rows = [row for row in self.rows.values() if row.pid > 1 and row.pid != os.getpid()]
        ranks = dict.fromkeys(sorted(rows, key=lambda row: row.cpu_percent, reverse=True)[:5]
                              + sorted(rows, key=lambda row: row.rss_bytes, reverse=True)[:5])
        heavy = []
        for row in ranks:
            owner = _ancestor(row.pid, self.rows, self.roots)
            executable = re.sub(r"[^\w .+-]", "_", os.path.basename(row.executable))[:60]
            heavy.append(f"- PID {row.pid} · {executable} · CPU {row.cpu_percent:g}% · "
                         f"RSS {row.rss_bytes / 1024 ** 2:.0f} MiB · agent {owner.name if owner else '不明'}")
        return "\n".join(heavy) or "重い process を確認できませんでした。"

    def tick(self, notify, clear):
        with self.lock:
            payload = self._refresh()
            values = payload["pressure"]
            reasons = payload["saturation_reasons"]
            now = time.monotonic()
            gap = self.previous_tick is not None and now - self.previous_tick > 3 * POLL_SECONDS
            self.previous_tick = now
            if not reasons:
                self.pressure_since = None
                healthy = (all(values[key] is not None for key in
                               ("load_per_core", "memory_available_bytes", "tmp_free_bytes"))
                           and (values["memory_total_bytes"] or 0) > 0
                           and (values["tmp_total_bytes"] or 0) > 0)
                if not healthy:
                    self.healthy_since = None
                    return
                if gap or self.healthy_since is None:
                    self.healthy_since = now
                if now - self.healthy_since >= RECOVERY_SECONDS:
                    clear()
                return
            self.healthy_since = None
            if gap or self.pressure_since is None:
                self.pressure_since = now
            if now - self.pressure_since < SATURATION_SECONDS:
                return
            heavy = self._heavy_processes()
            roster = self.roster
        notify(values, reasons, heavy, roster)

    def run(self, stop, notify, clear):
        while not stop.is_set():
            try:
                self.tick(notify, clear)
            except Exception:
                logging.exception("Machine resource observation failed")
            stop.wait(POLL_SECONDS)
