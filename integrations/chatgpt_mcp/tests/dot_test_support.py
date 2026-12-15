"""Isolated helpers for dot binding, mail store, and tool provider tests."""
from __future__ import annotations

import json
from pathlib import Path
import threading

from orrery_chatgpt_mcp.model import DashboardError


INSTANCE = "01234567-89ab-cdef-0123-456789abcdef"
PROJECT = "/fixture/project"


def private_dir(path: Path) -> Path:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def private_json(path: Path, value: dict) -> Path:
    path.write_text(json.dumps(value, sort_keys=True), encoding="utf-8")
    path.chmod(0o600)
    return path


def connection_profile(root: Path, *, scope: str = "project", instance: str = INSTANCE,
                       project: str = PROJECT) -> dict:
    runtime = private_dir(root / "runtime")
    value = {
        "kind": "orrery-mail-connection-v1",
        "mcp_url": "http://127.0.0.1:19399/api/",
        "management_socket": str(private_dir(root / "sock") / "m.sock"),
        "runtime_dir": str(runtime),
        "http_bearer_mode": "disabled",
        "expected_server_instance_id": instance,
    }
    if scope == "instance":
        value.update(scope_mode="instance", canonical_project_key=project)
    private_json(root / "connection.json", value)
    return value


class FakeMailClient:
    def __init__(self, *, instance: str = INSTANCE, scope: str = "project",
                 health_overrides: dict | None = None):
        self.instance = instance
        self.scope = scope
        self.health_overrides = health_overrides or {}
        self.register_calls = []
        self.retire_calls = []
        self.send_calls = []
        self.next_id = 41
        self.send_result = None

    def _call_tool_object(self, name, arguments):
        if name == "health_check":
            return {"status": "ok", "server_instance_id": self.instance, "scope_mode": self.scope,
                    **self.health_overrides}
        if name == "register_agent":
            self.register_calls.append(dict(arguments))
            return {"name": arguments["name"], "id": self.next_id,
                    "registration_token": arguments.get("registration_token")}
        if name == "send_message":
            self.send_calls.append(dict(arguments))
            if self.send_result is not None:
                return self.send_result
            return {"deliveries": [{"payload": {"id": 501, "from": arguments["sender_name"],
                                               "to": arguments["to"], "thread_id": arguments.get("thread_id")}}],
                    "count": 1, "verified_sender": True}
        raise AssertionError("unexpected tool " + name)

    def whois(self, *, project_key, agent_name, registration_token=None, **kwargs):
        return {"id": 7, "name": agent_name, "project_id": 1, "program": "fixture", "retired_at": None}

    def retire_agent(self, *, project_key, agent_name, registration_token):
        self.retire_calls.append({"project_key": project_key, "agent_name": agent_name})
        return {"status": "retired", "agent_name": agent_name, "project_key": project_key}

    def fetch_inbox(self, *, project_key, agent_name, registration_token=None, limit=20,
                    include_bodies=False, since_id=None, **kwargs):
        return []

    def acknowledge_message(self, *, project_key, agent_name, message_id, registration_token=None):
        return {"message_id": message_id, "acknowledged": True,
                "acknowledged_at": "2026-01-01T00:00:00Z", "read_at": "2026-01-01T00:00:00Z"}

    def send_message(self, **kwargs):
        self.send_calls.append(dict(kwargs))
        return self._call_tool_object("send_message", kwargs)


class StubRuntime:
    def __init__(self, profile: dict, connection: dict, *, client: FakeMailClient | None = None):
        self.profile = profile
        self.connection = connection
        self.client = client or FakeMailClient(instance=connection["expected_server_instance_id"],
                                                scope=connection.get("scope_mode", "project"))
        self.inbox = []
        self.sent = []
        self.whois_rows = {}
        self.ack_calls = []
        self.verify_calls = []
        self.verify_health_flags = []
        self.fetch_calls = []
        self.closed = False
        self._closed = threading.Event()
        self.ack_error = None
        self.ack_acknowledged = True
        self.verify_error = None
        self.send_error = None
        self.send_results = []
        self.health = {"status": "ok", "server_instance_id": connection["expected_server_instance_id"],
                       "scope_mode": connection.get("scope_mode", "project")}
        self.version = None

    def verify(self, *, dashboard=None, check_http_health=True):
        self.verify_calls.append(dashboard)
        self.verify_health_flags.append(check_http_health)
        if self.verify_error is not None:
            raise self.verify_error
        return {
            "health": self.health,
            "version": self.version or {"name": "orrery-telemetry", "version": "test", "api": 39,
                                        "scope_mode": self.connection.get("scope_mode", "project")},
            "binding": self.binding_summary(),
        }

    def binding_summary(self):
        return {
            "name": self.profile["name"],
            "agent_id": self.profile["agent_id"],
            "project_key": self.profile["project_key"],
            "scope_mode": self.connection.get("scope_mode", "project"),
            "server_instance_id": self.connection["expected_server_instance_id"],
        }

    def whois(self, name):
        if name in self.whois_rows:
            row = self.whois_rows[name]
            if isinstance(row, Exception):
                raise row
            return row
        return {"id": 7, "name": name, "project_id": 1, "program": "fixture", "retired_at": None}

    def fetch_inbox(self, *, limit=1000, include_bodies=True, since_id=None):
        self.fetch_calls.append({"limit": limit, "include_bodies": include_bodies, "since_id": since_id})
        rows = [row for row in self.inbox if since_id is None or row["id"] > since_id]
        rows.sort(key=lambda row: row["id"], reverse=True)
        result = []
        for row in rows[:limit]:
            item = dict(row)
            item.setdefault("project_id", 1)
            item.setdefault("sender_id", 1)
            item.setdefault("thread_id", None)
            item.setdefault("importance", "normal")
            item.setdefault("created_ts", "2026-01-01T00:00:00+00:00")
            if include_bodies:
                item.setdefault("body_md", f"body-{row['id']}")
            else:
                item.pop("body_md", None)
            result.append(item)
        return result

    def acknowledge_message(self, message_id):
        self.ack_calls.append(message_id)
        if self.ack_error is not None:
            raise self.ack_error
        return {"message_id": message_id, "acknowledged": self.ack_acknowledged,
                "acknowledged_at": "2026-01-01T00:00:00Z" if self.ack_acknowledged else None,
                "read_at": "2026-01-01T00:00:00Z" if self.ack_acknowledged else None}

    def send_message(self, **kwargs):
        self.sent.append(dict(kwargs))
        if self.send_error is not None:
            raise self.send_error
        if self.send_results:
            outcome = self.send_results.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return {"deliveries": [{"payload": {"id": 700 + len(self.sent), "to": kwargs["to"]}}],
                "count": 1, "verified_sender": True}

    def close(self):
        self.closed = True
        self._closed.set()


class FakeDashboard:
    def __init__(self, version: dict | None = None, roster: dict | None = None,
                 peer_snapshot=None):
        self.version = version if version is not None else {
            "name": "orrery-telemetry", "version": "test", "api": 39, "scope_mode": "project"}
        self.roster = roster if roster is not None else {
            "history_days": 30, "scope_mode": "project", "project_key": PROJECT, "agents": []}
        self.peer_snapshot = peer_snapshot
        self.calls = []

    def read(self, path):
        self.calls.append(path)
        if path == "/api/version":
            return dict(self.version)
        if path == "/api/agents?days=30":
            return dict(self.roster)
        if path == "/api/peer-snapshot":
            value = self.peer_snapshot
            if isinstance(value, Exception):
                raise value
            if value is None:
                raise DashboardError("peer snapshot unavailable")
            return value
        raise AssertionError("unexpected route " + path)


def make_message(message_id: int, sender: str = "AmberLake", *, subject: str = "subject",
                 body: str | None = None, thread_id: str | None = None,
                 importance: str = "normal") -> dict:
    return {
        "id": message_id,
        "from": sender,
        "subject": subject,
        "body_md": body if body is not None else f"body-{message_id}",
        "thread_id": thread_id,
        "importance": importance,
    }


class RecordingBroker:
    def __init__(self):
        self.events = []
        self.delivery_guard = None
        self.wake_calls = 0

    def wake(self):
        self.wake_calls += 1

    def enqueue_mail_event(self, payload, *, event_id=None):
        self.events.append((event_id, payload))
        return {"queued": True, "event_id": event_id}
