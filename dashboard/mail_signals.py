"""Read-only signal inventory and opt-in pruning; never opens the Mail DB."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cache
import json
import os
import runpy
from pathlib import Path
import stat
import subprocess
import time

# A recently stopped recipient can resume and still receive its notification.
ORPHAN_AGE_SECONDS = 24 * 60 * 60
EDITOR_BLOCK_AGE_SECONDS = 3 * 60
# Older watcher state used a fixed two-minute observation window.
DEFAULT_DRAFT_OBSERVATION_TTL = 120


def _positive_env(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, ""))
    except ValueError:
        return default
    return value if value > 0 else default


# The watcher prunes spent notification rows and caps how many it keeps. This
# value is only for reporting: the watcher owns the actual write, and both read
# the same environment override so health cannot disagree with it.
NOTIFICATION_STATE_MAX_ENTRIES = _positive_env("AGENTSTACK_NOTIFY_STATE_MAX_ENTRIES", 20000)


@dataclass(frozen=True)
class Signal:
    path: Path
    agent: str
    info: os.stat_result
    message_key: str | None = None

    @property
    def identity(self):
        info = self.info
        return f'{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}'


@cache
def _tmux_api(path: str):
    """Compile the tmux helper once; its own _SETTINGS cache still checks stamps."""
    return runpy.run_path(path)


def session_names() -> set[str] | None:
    """Unknown is not absent: tool errors/timeouts must retain backlog."""
    try:
        helper=Path(__file__).resolve().parents[1]/'bin/lib/runtime_tmux.py'
        if not helper.is_file():return None
        api=_tmux_api(str(helper))
        home=Path(os.environ.get('AGENTSTACK_HOME',str(Path(__file__).resolve().parents[1])))
        consumer=api['LegacyConsumer'](home)
        result=consumer.command(['list-sessions','-F','#{session_name}'])
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return None
    if result.returncode == 0:
        return set(result.stdout.splitlines())
    return None


def inventory(agent_dirs: list[str]) -> list[Signal]:
    """Both per-message and legacy layouts, without following symlinks."""
    signals = []
    for root in agent_dirs:
        try:
            with os.scandir(root) as agents:
                for agent in agents:
                    try:
                        if agent.is_file(follow_symlinks=False) and agent.name.endswith('.signal'):
                            signals.append(Signal(Path(agent.path), agent.name[:-7], agent.stat(follow_symlinks=False)))
                        elif agent.is_dir(follow_symlinks=False):
                            with os.scandir(agent.path) as files:
                                for file in files:
                                    try:
                                        if file.name.endswith('.signal') and file.is_file(follow_symlinks=False):
                                            signals.append(Signal(Path(file.path), agent.name,
                                                                  file.stat(follow_symlinks=False),
                                                                  file.name.removesuffix('.signal')))
                                    except OSError:
                                        continue
                    except OSError:
                        # A successful delivery can remove a recipient mid-scan.
                        continue
        except OSError:
            continue
    return signals


def is_orphan(signal: Signal, sessions: set[str] | None, runtime_dir: Path, now: float) -> bool:
    # Even a broken headless manifest belongs to the headless retry path. Do
    # not hide failed headless deliveries just because they have no tmux pane.
    return (sessions is not None and signal.agent not in sessions
            and now - signal.info.st_mtime >= ORPHAN_AGE_SECONDS
            and not os.path.lexists(runtime_dir / 'persistent' / f'{signal.agent}.json'))


def _blocked_recipients(signals: list[Signal], state: dict, now: float) -> list[str]:
    delayed = {}
    for entry in state.values():
        if not isinstance(entry, dict) or entry.get('last_result') == 'success' or entry.get('terminal'):
            continue
        since = entry.get('editor_blocked_since_epoch')
        attempted = entry.get('last_attempt_epoch')
        agent, key = entry.get('agent'), entry.get('msg_key')
        if (isinstance(since, int) and 0 < since <= now - EDITOR_BLOCK_AGE_SECONDS
                and isinstance(attempted, int) and since <= attempted <= now
                and isinstance(agent, str) and isinstance(key, str)):
            delayed.setdefault(agent, {})[key] = attempted

    blocked = set()
    for signal in signals:
        attempts = delayed.get(signal.agent, {})
        if signal.message_key is None:
            # The old one-file layout can be replaced by a newer signal.
            # The watcher records seconds, so compare at the same resolution.
            matching = any(attempted >= int(signal.info.st_mtime) for attempted in attempts.values())
        else:
            matching = signal.message_key in attempts
        if matching:
            blocked.add(signal.agent)
    return sorted(blocked)


def read_notification_state(path):
    try:
        state = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


_TERMINAL_DELIVERY = {
    ('watcher-terminal', 'success'): 'shown',
    ('watcher', 'session_not_found'): 'no_session',
    # Already read, a row of an older watcher, or not important enough to type.
    ('watcher', 'success'): None,
    ('watcher', 'below_min_importance'): None,
}


# A child's first task Mail is sent before tmux creates its session, so the
# watcher can record session_not_found right after registration. Omit only
# that state (never mark it shown).
STARTUP_GRACE_SECONDS = 120


def terminal_delivery(state, ids, recipients, *, startup_windows=None):
    """{Mail id: {recipient: {state, ts_unix}}}: whether each notice appeared in a terminal.

    This is only what the watcher recorded, never inferred from the read or ACK
    times. The watcher keeps one record for all projects, by name, and looks for
    a tmux session whatever the recipient is, so only `recipients`, {Mail id:
    names of those that have one here}, are listed. A recipient that is left out
    has no clear record, which does not mean undelivered: rows go about a week
    after the last attempt, and headless recipients and other machines are not
    typed into a terminal at all.
    """
    found = {number: {} for number in ids}
    for entry in state.values():
        key = entry.get('msg_key') if isinstance(entry, dict) else None
        if not isinstance(key, str) or key not in found:
            continue
        source = entry.get('source')
        agent = entry.get('agent')
        shown = _TERMINAL_DELIVERY.get((source, entry.get('last_result')), 'unconfirmed' if source == 'watcher' else None)
        if not shown or agent not in recipients.get(key, ()):
            continue
        attempt = entry.get('last_attempt_epoch')
        if shown == 'no_session' and startup_windows:
            limit = startup_windows.get(key, {}).get(agent)
            if limit is not None and type(attempt) in (int, float) and attempt <= limit:
                continue
        found[key][agent] = {'state': shown, 'ts_unix': attempt}
    return found


def notification_state_stats(path, state=None, *, maximum=None):
    """Report the size of the delivery cache without changing it.

    ``over_limit`` is True once the cache reaches twice the watcher's cap. The
    watcher prunes spent rows on every write, so this is the signal that
    pruning could not keep up (usually a large live-signal backlog).
    """
    if state is None:
        state = read_notification_state(path)
    maximum = maximum or NOTIFICATION_STATE_MAX_ENTRIES
    entries = len(state)
    try:
        size = Path(path).stat().st_size
    except OSError:
        size = 0
    return {
        'notification_state_entries': entries,
        'notification_state_bytes': size,
        'notification_state_limit': maximum,
        'notification_state_over_limit': entries > 2 * maximum,
    }


def stuck_drafts(signals, state, now):
    by_signal = {(signal.agent, signal.identity): signal for signal in signals}
    for key, entry in state.items():
        if not isinstance(entry, dict) or entry.get('terminal') or entry.get('last_result') == 'success':
            continue
        episode = entry.get('owned_draft')
        if not isinstance(episode, dict):
            continue
        agent, identity = entry.get('agent'), episode.get('signal')
        if not isinstance(agent, str) or not isinstance(identity, str):
            continue
        signal = by_signal.get((agent, identity))
        if signal is None:
            continue
        since, attempted = episode.get('since'), entry.get('last_attempt_epoch')
        ttl = episode.get('observation_ttl', DEFAULT_DRAFT_OBSERVATION_TTL)
        if (type(since) is int and type(attempted) is int
                and type(ttl) is int and ttl > 0
                and 0 < since <= min(attempted, now - EDITOR_BLOCK_AGE_SECONDS)
                and now - ttl <= attempted <= now):
            yield key, signal, episode


STALLED_WAIT_COUNT = 3
STALLED_OBSERVATION_TTL = _positive_env("AGENTSTACK_MAIL_STALL_TTL", 600)
# These reasons mean the watcher actually read a draft in the editor.
DRAFT_REASONS = frozenset({'draft_not_confirmed', 'editor_not_empty'})
NO_INPUT_REASONS = frozenset({'input_not_found'})


def stalled_attempts(signals, state, now, *, read_receipt=None):
    """Repeated failures for a notification whose signal still exists.

    ``read_receipt(signal)`` may return ``read``; those rows are already
    consumed and must not produce a stale notice.  Ownership is not required:
    a draft we could not verify still leaves the recipient unable to receive
    mail.
    """
    by_signal = {(signal.agent, signal.message_key): signal for signal in signals}
    for key, entry in state.items():
        if not isinstance(entry, dict) or entry.get('terminal') or entry.get('last_result') == 'success':
            continue
        agent, message = entry.get('agent'), entry.get('msg_key')
        count, attempted = entry.get('wait_count'), entry.get('last_attempt_epoch')
        since = entry.get('editor_blocked_since_epoch')
        if (not isinstance(agent, str) or not isinstance(message, str)
                or not isinstance(count, int) or count < STALLED_WAIT_COUNT
                or not isinstance(attempted, int)
                or not (now - STALLED_OBSERVATION_TTL <= attempted <= now)
                or not isinstance(since, int) or not 0 < since <= attempted):
            continue
        signal = by_signal.get((agent, message))
        if signal is None:
            continue
        if read_receipt is not None and read_receipt(signal) == 'read':
            continue
        yield key, signal, entry


def draft_evidence(entry):
    """True only when a draft was read, not merely an unconfirmed delivery."""
    return entry.get('wait_reason') in DRAFT_REASONS or bool(entry.get('owned_draft'))


def stalled_kind(entry):
    """The strongest truthful description of this blocked delivery."""
    if draft_evidence(entry):
        return 'draft'
    if entry.get('wait_reason') == 'notice_will_not_fit':
        return 'fit'
    if entry.get('wait_reason') in NO_INPUT_REASONS:
        return 'no_input'
    return 'unconfirmed'


def update_stalled_alert(path, agent, since, now, pending):
    """Claim one repeated-failure alert for this recipient's episode.

    ``pending`` holds the message keys still waiting for this recipient. The
    watcher keeps rows of finished messages for days, and those must not
    count as part of a later episode.
    """
    import fcntl

    path = Path(path)
    with path.with_suffix(path.suffix + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_notification_state(path)
        active = {}
        for key, entry in state.items():
            if (not isinstance(entry, dict) or entry.get('agent') != agent
                    or entry.get('msg_key') not in pending
                    or entry.get('last_result') == 'success' or entry.get('terminal')):
                continue
            attempt = entry.get('editor_blocked_since_epoch')
            if isinstance(attempt, int) and attempt > 0:
                active[key] = entry
        if not active:
            return False
        # Keep one episode until every notification for this recipient clears:
        # resolving one of two messages must not produce a second notice.
        claimed = [entry['stalled_alert_since'] for entry in active.values()
                   if isinstance(entry.get('stalled_alert_since'), int)]
        episode = min(claimed or [entry['editor_blocked_since_epoch'] for entry in active.values()])
        if len(claimed) == len(active) or (not claimed and episode != since):
            return False
        for entry in active.values():
            entry['stalled_alert_since'] = episode
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)
        return not claimed


def claim_draft_alert(path, key, signal, episode, now):
    """Claim the alert for one verified draft that is still pending."""
    import fcntl

    path = Path(path)
    with path.with_suffix(path.suffix + '.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = read_notification_state(path)
        entry = state.get(key)
        if not isinstance(entry, dict) or entry.get('owned_draft') != episode or episode.get('alert_claimed'):
            return False
        try:
            current = Signal(signal.path, signal.agent, signal.path.lstat(), signal.message_key)
        except OSError:
            return False
        if not stat.S_ISREG(current.info.st_mode) or next(stuck_drafts([current], {key: entry}, now), None) is None:
            return False
        entry['owned_draft']['alert_claimed'] = True
        tmp = path.with_suffix(path.suffix + '.tmp')
        tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)
        return True


def _codex_app_stopped_recipients(signals: list[Signal], state: dict, now: float, *, read_receipt=None) -> list[str]:
    stopped = {
        (e.get('agent'), e.get('msg_key')) for e in state.values()
        if isinstance(e, dict) and not e.get('terminal') and e.get('last_result') == 'codex_app_bridge_stopped'
        and type(e.get('last_attempt_epoch')) is int and now - STALLED_OBSERVATION_TTL <= e['last_attempt_epoch'] <= now
    }
    return sorted({s.agent for s in signals if (s.agent, s.message_key) in stopped
                   and (read_receipt is None or read_receipt(s) != 'read')})


def counts(agent_dirs: list[str], runtime_dir: str, now: float, *,
           notification_state: dict | None = None, signals: list[Signal] | None = None,
           read_receipt=None) -> dict:
    if signals is None:
        signals = inventory(agent_dirs)
    sessions = session_names() if signals else set()
    orphans = sum(is_orphan(signal, sessions, Path(runtime_dir), now) for signal in signals)
    present = [signal for signal in signals if sessions is None or signal.agent in sessions]
    state = notification_state or {}
    return {'signal_count': len(signals), 'orphan_signal_count': orphans,
            'actionable_signal_count': len(signals) - orphans,
            'signal_sessions_known': sessions is not None,
            'blocked_recipients': _blocked_recipients(present, state, now),
            'codex_app_stopped_recipients': _codex_app_stopped_recipients(
                signals, state, now, read_receipt=read_receipt),
            'stalled_recipients': sorted({signal.agent for _, signal, _
                                          in stalled_attempts(present, state, now,
                                                              read_receipt=read_receipt)})}


@contextmanager
def _directory_fd(path: Path):
    """Anchor every ancestor without following links, including signals itself."""
    path = path.absolute()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor, flags)
    try:
        for part in path.parts[1:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        yield fd
    finally:
        os.close(fd)


def prune(signals_dir: Path, runtime_dir: Path, *, apply: bool = False) -> int:
    """Only old absent-recipient signals under signals/projects/*/agents.

    Re-probe sessions immediately before unlink. Directory fds and a final
    identity/mtime check prevent following a replacement symlink or deleting a
    refreshed signal from a Mail writer. No directories or state files deleted.
    """
    root = signals_dir.absolute()
    if root.is_symlink():
        raise ValueError('signals directory must not be a symlink')
    projects = root / 'projects'
    agent_dirs = [str(path / 'agents') for path in projects.iterdir()
                  if path.is_dir() and not path.is_symlink()] if projects.exists() else []
    candidates = inventory(agent_dirs)
    sessions = session_names()
    if sessions is None:
        raise ValueError('cannot confirm tmux sessions; no signals removed')
    removed = 0
    for signal in candidates:
        if not is_orphan(signal, sessions, runtime_dir, time.time()):
            continue
        relative = signal.path.absolute().relative_to(root)
        # No recursion or arbitrary paths: exactly the Mail signal layouts.
        if len(relative.parts) not in (4, 5) or relative.parts[0] != 'projects' or relative.parts[2] != 'agents':
            continue
        try:
            with _directory_fd(root / relative.parent) as fd:
                current = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(current.st_mode) or (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size) != (signal.info.st_dev, signal.info.st_ino, signal.info.st_mtime_ns, signal.info.st_size):
                    continue
                if apply:
                    # Recheck live destination and headless ownership at deletion.
                    if not is_orphan(signal, session_names(), runtime_dir, time.time()):
                        continue
                    latest = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
                    if (latest.st_dev, latest.st_ino, latest.st_mtime_ns, latest.st_size) != (current.st_dev, current.st_ino, current.st_mtime_ns, current.st_size):
                        continue
                    os.unlink(relative.name, dir_fd=fd)
                print(('removed: ' if apply else 'would remove: ') + str(signal.path))
                removed += 1
        except OSError:
            continue
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description='Preview old orphan Mail signals; --prune deletes only confirmed candidates.')
    home = Path.home() / '.agentstack'
    mail_home = Path(os.environ.get('AGENTSTACK_MAIL_HOME', str(home / 'mail')))
    parser.add_argument('--signals-dir', type=Path, default=Path(os.environ.get('AGENTSTACK_SIGNALS_DIR', str(mail_home / 'signals'))))
    parser.add_argument('--runtime-dir', type=Path, default=Path(os.environ.get('AGENTSTACK_RUNTIME_DIR', str(home / 'runtime'))))
    parser.add_argument('--prune', action='store_true')
    args = parser.parse_args()
    try:
        count = prune(args.signals_dir.expanduser(), args.runtime_dir.expanduser(), apply=args.prune)
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + '\n')
    print(f'{count} signals ' + ('removed' if args.prune else 'eligible; rerun with --prune to remove'))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
