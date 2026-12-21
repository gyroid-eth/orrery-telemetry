"""Opt-in outbound Bearer webhook notifier for metadata-only Mail push."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import stat
import threading
import time
from typing import Callable, Mapping

from .dot_events import (
    DEFAULT_RETRY_DELAYS,
    EVENT_NAME,
    RATE_LIMIT_PER_MINUTE,
    RATE_WINDOW_SECONDS,
    _normalize_payload,
    _validate_event_id,
    pause_state,
)
from .dot_webhook import (
    WebhookClient,
    WebhookError,
    WebhookPausedError,
    parse_callback_url,
)
from .server import ConfigurationError

MAX_NOTIFY_BODY_BYTES = 32 * 1024
MAX_TOKEN_FILE_BYTES = 4096
MAX_QUEUE = 256
_MAX_SEEN_IDS = 4096
# Webhook receivers such as MuseKnock validate X-Event-Type against
# /^[a-z0-9][a-z0-9_-]{0,63}$/ (dots are rejected with HTTP 400).
# The JSON body "event" field retains EVENT_NAME ("orrery.mail.received").
WEBHOOK_EVENT_TYPE = "orrery-mail-received"


def _read_bearer_token_file(raw_path: str) -> str:
    path = Path(raw_path)
    if not path.is_absolute():
        raise ConfigurationError("ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE must be absolute")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        raise ConfigurationError("notify webhook token file is unavailable") from None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1
        ):
            raise ConfigurationError(
                "notify webhook token file must be an owner-only (0600) regular file without links"
            )
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_TOKEN_FILE_BYTES + 1)
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_TOKEN_FILE_BYTES:
        raise ConfigurationError("notify webhook token file is too large")
    try:
        token = raw.decode("utf-8").rstrip("\r\n")
        token.encode("ascii")
    except UnicodeError:
        raise ConfigurationError("invalid notify webhook token") from None
    if not token or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in token):
        raise ConfigurationError("invalid notify webhook token")
    return token


@dataclass(frozen=True)
class NotifyWebhookConfig:
    """Validated opt-in webhook destination and Bearer token (redacted from repr)."""

    url: str = field(repr=False)
    token: str = field(repr=False)

    def target_digest(self) -> str:
        return hashlib.sha256(self.url.encode("utf-8")).hexdigest()

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "NotifyWebhookConfig | None":
        raw_url = env.get("ORRERY_MCP_NOTIFY_WEBHOOK_URL")
        raw_token_file = env.get("ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE")
        url_set = bool(raw_url)
        token_set = bool(raw_token_file)
        if not url_set and not token_set:
            if raw_url is not None or raw_token_file is not None:
                raise ConfigurationError(
                    "ORRERY_MCP_NOTIFY_WEBHOOK_URL and ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE "
                    "must both be non-empty when set"
                )
            return None
        if not url_set or not token_set:
            raise ConfigurationError(
                "both ORRERY_MCP_NOTIFY_WEBHOOK_URL and "
                "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE are required"
            )
        try:
            parse_callback_url(raw_url)
        except WebhookError as exc:
            raise ConfigurationError(
                f"invalid ORRERY_MCP_NOTIFY_WEBHOOK_URL: {exc.reason}"
            ) from None
        assert raw_url is not None and raw_token_file is not None
        return cls(url=raw_url, token=_read_bearer_token_file(raw_token_file))


def _encode_notify_body(event_id: str, data: dict, subject: str) -> bytes:
    body_obj = {
        "event_id": event_id,
        "event": EVENT_NAME,
        "message_id": data["message_id"],
        "from": data["from"],
        "machine": data["machine"],
        "subject": subject,
        "thread_id": data["thread_id"],
        "importance": data["importance"],
        "received_at": data["received_at"],
    }
    return json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _prepare_notify_event(
    payload: dict, event_id: str | None
) -> tuple[str, bytes, dict[str, str]]:
    data = _normalize_payload(payload)
    chosen = _validate_event_id(
        event_id if event_id is not None else f"evt_mail_{data['message_id']}"
    )
    subject = data["subject"]
    body = _encode_notify_body(chosen, data, subject)
    if len(body) > MAX_NOTIFY_BODY_BYTES:
        lo, hi = 0, len(subject)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if len(_encode_notify_body(chosen, data, subject[:mid])) <= MAX_NOTIFY_BODY_BYTES:
                lo = mid
            else:
                hi = mid - 1
        body = _encode_notify_body(chosen, data, subject[:lo])
        if len(body) > MAX_NOTIFY_BODY_BYTES:
            raise ValueError("notify payload exceeds 32 KiB")
    guard_data = {"from": data["from"], "machine": data["machine"]}
    return chosen, body, guard_data


class NotifyWebhookSender:
    """Asynchronous, SSRF-safe Bearer webhook dispatcher using DotMailStore outbox events."""

    def __init__(
        self,
        state_dir: Path,
        config: NotifyWebhookConfig,
        *,
        webhook_client: WebhookClient | None = None,
        retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
        rate_limit: int = RATE_LIMIT_PER_MINUTE,
        max_queue: int = MAX_QUEUE,
        clock: Callable[[], float] | None = None,
    ):
        self.state_dir = Path(state_dir)
        self.config = config
        self.target_digest = config.target_digest()
        self.webhook = webhook_client or WebhookClient()
        self.retry_delays = tuple(retry_delays)
        self.rate_limit = rate_limit
        self.max_queue = max(1, int(max_queue))
        self._mono = clock or time.monotonic
        self.delivery_guard: Callable[[dict], bool] | None = None
        self._cond = threading.Condition()
        self._queue: deque[tuple[str, bytes, dict[str, str]]] = deque()
        self._seen_order: deque[str] = deque()
        self._seen: set[str] = set()
        self._attempt_times: deque[float] = deque()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_error: str | None = None

    def start(self) -> None:
        with self._cond:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="orrery-notify-webhook", daemon=True
            )
            self._thread.start()

    def close(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=12.0)
            self._thread = None

    def wake(self) -> None:
        with self._cond:
            self._cond.notify_all()

    def status(self) -> dict[str, object]:
        with self._cond:
            return {"enabled": True, "last_error": self._last_error}

    def enqueue_mail_event(
        self, payload: dict, *, event_id: str | None = None
    ) -> dict[str, object]:
        chosen, body, guard_data = _prepare_notify_event(payload, event_id)
        with self._cond:
            if chosen in self._seen:
                return {"event_id": chosen, "queued": False, "duplicate": True}
            if len(self._queue) >= self.max_queue:
                raise RuntimeError("notify_queue_full")
            self._seen.add(chosen)
            self._seen_order.append(chosen)
            if len(self._seen_order) > _MAX_SEEN_IDS:
                self._seen.discard(self._seen_order.popleft())
            self._queue.append((chosen, body, guard_data))
            self._cond.notify_all()
        return {"event_id": chosen, "queued": True, "duplicate": False}

    def _set_error(self, code: str | None) -> None:
        with self._cond:
            self._last_error = code

    def _allow_send(self, guard_data: dict[str, str]) -> bool:
        if self._stop.is_set() or pause_state(self.state_dir):
            return False
        guard = self.delivery_guard
        if guard is not None:
            try:
                if not guard({"event_data": guard_data}):
                    return False
            except Exception:
                return False
        return True

    def _consume_rate_slot(self) -> bool:
        now = self._mono()
        while self._attempt_times and now - self._attempt_times[0] >= RATE_WINDOW_SECONDS:
            self._attempt_times.popleft()
        if len(self._attempt_times) >= self.rate_limit:
            return False
        self._attempt_times.append(now)
        return True

    def _deliver_one(self, event_id: str, body: bytes, guard_data: dict[str, str]) -> None:
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.config.token}",
            "X-Event-Type": WEBHOOK_EVENT_TYPE,
            "Idempotency-Key": event_id,
        }
        for delay in (0.0, *self.retry_delays):
            if delay > 0 and self._stop.wait(timeout=delay):
                return
            if self._stop.is_set():
                return
            if not self._allow_send(guard_data):
                self._set_error("dot_paused" if pause_state(self.state_dir) else "delivery_not_allowed")
                return
            if not self._consume_rate_slot():
                self._set_error("rate_limited")
                return
            try:
                response = self.webhook.post_headers(
                    self.config.url,
                    headers,
                    body,
                    allow_send=lambda: self._allow_send(guard_data),
                )
            except WebhookPausedError:
                self._set_error("dot_paused" if pause_state(self.state_dir) else "delivery_not_allowed")
                return
            except WebhookError as exc:
                self._set_error(exc.reason)
                if exc.reason == "dot_paused" or not exc.retryable:
                    return
                continue
            except Exception:
                self._set_error("delivery_failed")
                return
            status = response.status
            if 200 <= status < 300:
                self._set_error(None)
                return
            self._set_error(f"http_{status}")
            if status >= 500 or status in (408, 425, 429):
                continue
            return

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stop.is_set():
                    self._cond.wait()
                if self._stop.is_set():
                    return
                event_id, body, guard_data = self._queue.popleft()
            self._deliver_one(event_id, body, guard_data)
