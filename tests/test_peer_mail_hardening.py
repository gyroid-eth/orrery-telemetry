"""Regression tests for peer pin validation and the edge-message name form."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agentstack_mail.peer_mail_https import generate_self_signed_ip_cert
from dashboard import server


def test_written_invalid_cert_pin_disables_the_peer_but_omitted_pin_is_derived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    self_cert = generate_self_signed_ip_cert(
        tmp_path / "self.pem", tmp_path / "self.key", bind_ip="127.0.0.1"
    )
    peer_cert = generate_self_signed_ip_cert(
        tmp_path / "peer.pem", tmp_path / "peer.key", bind_ip="127.0.0.1"
    )
    bad_entry = {
        "base_url": "https://127.0.0.1:18767",
        "ca_cert_path": peer_cert["cert_path"],
    }
    config = {
        "enabled": True,
        "self_label": "self",
        "tls_cert_path": self_cert["cert_path"],
        "tls_key_path": self_cert["key_path"],
        "peers": {
            "short-pin": {**bad_entry, "cert_sha256": "a" * 63},
            "non-hex-pin": {**bad_entry, "cert_sha256": "g" * 64},
            "not-a-string-pin": {**bad_entry, "cert_sha256": 123},
            "omitted-pin": bad_entry,
        },
    }
    cfg_path = tmp_path / "peer-mail.json"
    cfg_path.write_text(json.dumps(config), encoding="utf-8")
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))

    loaded = server._load_peer_snapshot_config()

    assert loaded is not None
    assert set(loaded["peers"]) == {"omitted-pin"}
    assert loaded["peers"]["omitted-pin"]["cert_sha256"] == peer_cert["cert_sha256"]


def test_edge_messages_accept_only_the_name_at_label_form(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_project_key", lambda: "project")

    class ReachedDatabase(Exception):
        pass

    def fail_db():
        raise ReachedDatabase

    monkeypatch.setattr(server, "_db", fail_db)

    with pytest.raises(ReachedDatabase):
        server.edge_messages_payload("LocalA", "RemoteBeta@node-b")

    for bad in ("LocalA!", "Remote@node@b", "@node-b", "Remote@"):
        payload = server.edge_messages_payload(bad, "LocalA")
        assert payload == {"ok": False, "error": "invalid agent name"}
