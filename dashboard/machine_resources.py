"""Low-cost host pressure and local Chromium process observation."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import logging
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time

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
GIB = 1024 ** 3
_BROWSER_NAMES = frozenset({
    "chrome", "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "google chrome", "google chrome for testing", "chrome-headless-shell", "headless_shell",
})


def _command(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, check=True,
                              errors="replace", timeout=3,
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
    return dict(cores=cores, load1=load, load_per_core=load / cores if cores and load is not None else None,
                memory_available_bytes=available, memory_total_bytes=total,
                tmp_free_bytes=tmp_free, tmp_total_bytes=tmp_total)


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
    agent_id: int
    pid: int | None
    started: str | None = None


@dataclass(frozen=True)
class Browser:
    id: str
    process: Process
    kind: str
    automation: bool
    profile: str | None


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
    profile = switches.get("--user-data-dir")
    executable = os.path.basename(args[0]).lower()
    headless = ("--headless" in switches and switches["--headless"] != "false"
                or executable in {"chrome-headless-shell", "headless_shell"})
    playwright = "ms-playwright" in Path(args[0]).parts
    automation = headless or playwright or executable == "google chrome for testing" or "--enable-automation" in switches
    kind = "headless" if headless else "automation" if automation else "chrome"
    # Include argv and birth in the opaque ID. Only the hash is published.
    identity = (str(process.pid), str(process.uid), process.started, process.executable, *args)
    browser_id = hashlib.sha256(b"\0".join(os.fsencode(value) for value in identity)).hexdigest()
    return Browser(browser_id, process, kind, automation, profile)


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


def _worktree_owner(path, root, agents):
    if not path or not os.path.isabs(path):
        return None
    try:
        parts = Path(path).resolve().relative_to(root).parts
    except (OSError, ValueError, RuntimeError):
        return None
    return agents.get(parts[0]) if len(parts) > 1 else None


class Monitor:
    def __init__(self, agents, worktree_root, start_token, owner_absent):
        self.agents = agents
        self.worktree_root = worktree_root
        self.start_token = start_token
        self.owner_absent = owner_absent
        self.lock = threading.Lock()
        self.sampled_at = float("-inf")
        self.payload = None
        self.owned = {}
        self.rows = self.roots = {}
        self.pressure_since = self.previous_tick = None

    def _sample(self):
        values = pressure()
        reasons = pressure_reasons(values)
        rows = processes()
        browsers = None if rows is None else []
        self.rows, self.roots = rows or {}, {}
        if rows is not None:
            candidates = [browser for row in rows.values() if row.uid == os.getuid()
                          and (browser := _browser(row))]
            if not candidates and not reasons:
                self.owned.clear()
                return dict(ok=True, ts=time.time(), pressure=values, saturation_reasons=reasons, browsers=[])
            agents, sessions = self.agents(rows)
            roots = {agent.pid: agent for agent in agents.values() if agent.pid}
            self.roots = roots.copy()
            worktree = Path(self.worktree_root()).resolve()
            owned = {}
            for browser in candidates:
                row = browser.process
                ancestor = _ancestor(row.pid, rows, roots)
                path_owner = _worktree_owner(browser.profile, worktree, agents)
                prior = self.owned.get(browser.id)
                owner = ancestor or prior or path_owner
                if any(agent and agent.agent_id != owner.agent_id for agent in (ancestor, prior, path_owner)):
                    owner = None
                if owner is None and not browser.automation:
                    continue
                if owner and (ancestor or prior):
                    owned[browser.id] = owner
                    self.roots[row.pid] = owner
                same_owner = owner and owner.name in agents and agents[owner.name].agent_id == owner.agent_id
                active = owner.name in sessions if same_owner and sessions is not None else None
                original = rows.get(owner.pid) if owner else None
                if original and original.started == owner.started:
                    active = True
                browsers.append(dict(id=browser.id, pid=row.pid, kind=browser.kind,
                                     agent=owner.name if owner else None, owner_active=active,
                                     age_seconds=row.age_seconds, cpu_percent=row.cpu_percent, rss_bytes=row.rss_bytes,
                                     can_close=bool(browser.automation and row.parent == 1
                                                    and browser.id in owned and active is False)))
            self.owned = owned
            browsers.sort(key=lambda row: (-row["cpu_percent"], row["pid"]))
        return dict(ok=True, ts=time.time(), pressure=values, saturation_reasons=reasons, browsers=browsers)

    def snapshot(self):
        with self.lock:
            if time.monotonic() - self.sampled_at >= CACHE_SECONDS:
                self.payload = self._sample()
                self.sampled_at = time.monotonic()
            return self.payload

    def close(self, browser_id):
        with self.lock:
            previous = self.owned.get(browser_id)
            self.sampled_at = float("-inf")
            payload = self._sample()
            browser = next((row for row in payload["browsers"] or [] if row["id"] == browser_id), None)
            if payload["browsers"] is None:
                return 503, "processes_unavailable"
            if browser is None:
                return 404, "browser_not_found"
            if not previous or not browser["can_close"] or not self.owner_absent(previous.name):
                return 409, "browser_not_closable"
            pid = browser["pid"]
            try:
                self._terminate(self.rows[pid], browser_id)
            except ProcessLookupError:
                return 404, "browser_not_found"
            except ValueError:
                return 409, "browser_changed"
            except OSError:
                return 503, "signal_unavailable"
            del self.owned[browser_id]
            return 200, None

    def _terminate(self, expected, browser_id):
        pid = expected.pid
        linux = sys.platform == "linux"
        if linux and not (hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal")):
            raise OSError("PID handles are unavailable")
        fd = os.pidfd_open(pid) if linux else None
        try:
            current = (processes(pid) or {}).get(pid)
            if current is None or current.parent != 1 or current.uid != os.getuid():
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
        self.snapshot()
        with self.lock:
            values = self.payload["pressure"]
            reasons = self.payload["saturation_reasons"]
            now = time.monotonic()
            gap = self.previous_tick is not None and now - self.previous_tick > 3 * POLL_SECONDS
            self.previous_tick = now
            if not reasons:
                self.pressure_since = None
                if all(values[key] is not None for key in
                       ("load_per_core", "memory_available_bytes", "tmp_free_bytes")):
                    clear()
                return
            if gap or self.pressure_since is None:
                self.pressure_since = now
            if now - self.pressure_since < SATURATION_SECONDS:
                return
            heavy = self._heavy_processes()
        notify(values, reasons, heavy)

    def run(self, stop, notify, clear):
        while not stop.is_set():
            try:
                self.tick(notify, clear)
            except Exception:
                logging.exception("Machine resource observation failed")
            stop.wait(POLL_SECONDS)
