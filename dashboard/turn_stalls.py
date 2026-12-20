"""Claim one parent Mail per stalled turn, durably and without repeats."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import threading
import time
import uuid

try:
    from .provider_stalls import locked_events, save_events
except ImportError:  # executable dashboard/server.py
    from provider_stalls import locked_events, save_events

RETENTION_SECONDS = 30 * 86400

REASONS = {
    "max_tokens": "出力の上限",
    "api_error": "API のエラー",
    "usage_limit": "利用上限",
}


def _reset(value) -> str:
    """A bounded reset time from the record, or empty when it has none."""
    if not isinstance(value, str) or not value.strip():
        return ""
    return " ".join(value.split())[:40]


def message(sample: dict) -> tuple[str, str]:
    """The subject names the child and reason; the body carries time and reason."""
    name = sample["name"]
    code = sample.get("reason_code")
    label = REASONS.get(code, "理由不明")
    detail = sample.get("reason") or "the last turn did not finish"
    when = datetime.fromtimestamp(
        sample["stall_at"], timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    lines = [
        "ORRERY Dashboard の自動通知です。",
        "",
        f"子 `{name}` の最後の turn が{label}で終わり、そのまま止まっています。",
        "",
        f"停止時刻: {when} (JST)",
        f"理由: {label}（{detail}）",
    ]
    if code == "usage_limit":
        reset = _reset(sample.get("reset"))
        if reset:
            lines.append(f"上限の回復: {reset}")
        lines += ["", "利用上限が戻るまで「続けて」と送っても、同じところで止まります。"
                      "時間をおくか、別のモデルの子へ作業を渡してください。"]
    else:
        lines += ["", "続けて作業させるには、子へ「続けて」と Mail を送ってください。"]
    return (f"{name} が{label}で停止", "\n".join(lines))


def claimed(path, name: str, at: int, *, window: int = 60):
    """The durable turn claim for this child near one stop, if any."""
    path = Path(path)
    if not path.exists():
        return None
    try:
        with locked_events(path) as (rows, _saved):
            for row in rows.values():
                if (row.get("name") == name
                        and abs(int(row.get("stall_at", 0)) - int(at)) <= window):
                    return dict(row)
    except (OSError, ValueError):
        return None
    return None


class Monitor:
    """One durable claim per (child, stopped turn)."""

    def __init__(self, path: Path, send):
        self.path = Path(path)
        self.send = send
        self._lock = threading.RLock()
        # A stop must survive two observations before it is announced.  This
        # gives the capacity monitor a full cycle to claim the same stop first.
        self._pending = {}

    @staticmethod
    def _key(sample: dict) -> str:
        # A harness restart changes the process generation without creating a
        # new stop.  The name and the turn's own end time identify the episode.
        return json.dumps([sample["project_key"], sample["name"], int(sample["stall_at"]),
                           sample.get("reason_code") or "unknown"])

    def _deliver(self, row, sample, now):
        if not sample.get("parent"):
            row["notification_status"] = "no_parent"
            return
        try:
            status = self.send(sample)
            row["notification_status"] = status if status in {
                "sent", "failed", "parent_unverified", "delivery_unknown"
            } else "delivery_unknown"
        except Exception:
            row["notification_status"] = "delivery_unknown"
            logging.warning("Stalled-turn delivery result is unknown for %s", sample["name"])
        if row["notification_status"] == "failed":
            row["retry_at"] = now + 60

    def tick(self, samples, *, now=None) -> None:
        now = time.time() if now is None else now
        samples = list(samples)
        # A quiet dashboard must not create the journal or take its lock.
        if not samples and not self.path.exists():
            self._pending.clear()  # an empty scan still breaks "two in a row"
            return
        with self._lock, locked_events(self.path) as (rows, saved):
            changed = False
            keys = set()
            for sample in samples:
                key = self._key(sample)
                keys.add(key)
                old = rows.get(key)
                if old is not None:
                    self._pending.pop(key, None)
                    if (old.get("notification_status") == "failed"
                            and old.get("attempts", 1) < 2
                            and now >= old.get("retry_at", 0)):
                        old["attempts"] = old.get("attempts", 1) + 1
                        old["notification_status"] = "delivery_unknown"
                        changed = True
                        # Commit the retry before a call whose result could be lost.
                        saved = save_events(self.path, rows, saved)
                        self._deliver(old, sample, now)
                    elif now - old.get("last_seen", now) >= 3600:
                        old["last_seen"] = now
                        changed = True
                    continue
                if key not in self._pending:
                    self._pending[key] = now
                    continue
                self._pending.pop(key, None)
                row = dict(sample, event_id=str(uuid.uuid4()), attempts=1,
                           notification_status="delivery_unknown", last_seen=now)
                rows[key] = row
                changed = True
                # Commit the claim before a call whose result could be lost.
                saved = save_events(self.path, rows, saved)
                self._deliver(row, sample, now)
            for key in set(self._pending) - keys:
                del self._pending[key]
            for key, row in list(rows.items()):
                if now - row.get("last_seen", now) >= RETENTION_SECONDS:
                    del rows[key]
                    changed = True
            if changed:
                save_events(self.path, rows, saved)
