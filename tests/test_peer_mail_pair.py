"""`agentstack-peer-mail pair / join / status`: connect two computers with one-line codes."""

from __future__ import annotations

import datetime
import json
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIL_SRC = REPO_ROOT / "packages" / "agentstack_mail" / "src"
if str(MAIL_SRC) not in sys.path:
    sys.path.insert(0, str(MAIL_SRC))

from agentstack_mail import peer_mail_cli  # noqa: E402
from agentstack_mail import peer_mail_pair as pm  # noqa: E402
from agentstack_mail.peer_mail import PeerMailConfig, load_peer_mail_config  # noqa: E402
from agentstack_mail.peer_mail_https import (  # noqa: E402
    PeerEndpoint,
    PeerMailHttpsServer,
    cert_sha256_fingerprint,
)

HARNESS_SCRIPT = REPO_ROOT / "scripts" / "peer-mail-isolated-pair.sh"
WRAPPER = REPO_ROOT / "bin" / "agentstack-peer-mail"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cert(tmp: Path, name: str, *, ip: str = "127.0.0.1", start_days: int = 0, end_days: int = 90) -> tuple[Path, Path]:
    """A Peer Mail style certificate with chosen validity (relative to now, in days)."""
    import ipaddress

    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, f"peer-mail-{name}")])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now + datetime.timedelta(days=start_days) - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=end_days))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(ip))]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp / f"{name}.pem", tmp / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    os.chmod(key_path, 0o600)
    return cert_path, key_path


class Node:
    """One isolated computer: its Mail data folder, AGENTSTACK_HOME and a recording mailctl."""

    def __init__(self, root: Path, name: str) -> None:
        self.dir = root / name
        self.dir.mkdir(parents=True)
        self.home = self.dir / "agentstack"
        (self.home / "bin").mkdir(parents=True)
        self.config = str(self.dir / "peer-mail.json")
        self.calls = self.dir / "mailctl.calls"
        self.fail = self.dir / "mailctl.fail"
        ctl = self.home / "bin" / "agentstack-mailctl"
        # Records each call; fails while mailctl.fail holds a positive count.
        ctl.write_text(
            "#!/bin/bash\n"
            f'echo "$1" >> "{self.calls}"\n'
            f'n=$(cat "{self.fail}" 2>/dev/null || echo 0)\n'
            f'if [[ "$n" -gt 0 ]]; then echo $((n - 1)) > "{self.fail}"; echo "start failed" >&2; exit 1; fi\n'
            'echo "ORRERY Mail restarted"\n',
            encoding="utf-8",
        )
        ctl.chmod(0o700)

    def restarts(self) -> int:
        return len(self.calls.read_text().split()) if self.calls.exists() else 0

    def data(self) -> dict[str, Any]:
        return json.loads(Path(self.config).read_text(encoding="utf-8"))


@pytest.fixture
def nodes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG", raising=False)
    monkeypatch.delenv("AGENTSTACK_MAIL_DB", raising=False)
    monkeypatch.setenv("AGENTSTACK_TAILSCALE", "")
    a, b = Node(tmp_path, "mac"), Node(tmp_path, "wsl")

    def use(node: Node) -> None:
        monkeypatch.setenv("AGENTSTACK_HOME", str(node.home))

    return a, b, use


def _pair(node: Node, use, **kw) -> dict[str, Any]:
    use(node)
    kw.setdefault("ip", "127.0.0.1")
    return pm.pair(config=node.config, **kw)


def _join(node: Node, use, code: str, **kw) -> dict[str, Any]:
    use(node)
    kw.setdefault("wait_seconds", 0)
    return pm.join(code, config=node.config, **kw)


# ---------------------------------------------------------------------------
# The connection code
# ---------------------------------------------------------------------------


def test_code_round_trip_holds_only_public_parts(tmp_path: Path) -> None:
    cert, key = _cert(tmp_path, "mac")
    code = pm.encode_code("mac", "127.0.0.1", 18766, cert)
    assert code.startswith(pm.CODE_PREFIX)
    assert set(code[len(pm.CODE_PREFIX) :]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
    assert len(code) < 700
    decoded = pm.decode_code(code)
    assert (decoded.label, decoded.ip, decoded.port) == ("mac", "127.0.0.1", 18766)
    assert decoded.cert_sha256 == cert_sha256_fingerprint(cert)
    assert decoded.base_url == "https://127.0.0.1:18766"
    assert b"PRIVATE" not in decoded.cert_pem
    # A code wrapped by a terminal or chat, or pasted with its quotes, still reads.
    wrapped = "\n".join(code[i : i + 70] for i in range(0, len(code), 70))
    assert pm.decode_code(f"'{wrapped}'\n").cert_sha256 == decoded.cert_sha256


@pytest.mark.parametrize(
    ("mangle", "message"),
    [
        (lambda c: c[:200], "incomplete or damaged"),
        (lambda c: c[:-40], "incomplete or damaged"),
        (lambda c: "hello", "not a connection code"),
        (lambda c: c.replace(pm.CODE_PREFIX, pm.CODE_PREFIX + "!"), "incomplete or damaged"),
    ],
)
def test_damaged_codes_are_refused_with_a_plain_reason(tmp_path: Path, mangle, message: str) -> None:
    cert, _ = _cert(tmp_path, "mac")
    code = pm.encode_code("mac", "127.0.0.1", 18766, cert)
    with pytest.raises(pm.PairError, match=message):
        pm.decode_code(mangle(code))


def test_expired_code_and_wrong_address_are_refused(tmp_path: Path) -> None:
    old, _ = _cert(tmp_path, "old", start_days=-100, end_days=-1)
    with pytest.raises(pm.PairError, match="expired"):
        pm.decode_code(pm.encode_code("mac", "127.0.0.1", 18766, old))
    other_ip, _ = _cert(tmp_path, "other", ip="127.0.0.2")
    with pytest.raises(pm.PairError, match="not for 127.0.0.1"):
        pm.decode_code(pm.encode_code("mac", "127.0.0.1", 18766, other_ip))


def test_short_fingerprint_is_the_first_64_bits() -> None:
    assert pm.short_fingerprint("ab12cd34ef567890" + "0" * 48) == "AB12-CD34-EF56-7890"


# ---------------------------------------------------------------------------
# pair
# ---------------------------------------------------------------------------


def test_pair_first_run_prepares_without_enabling(nodes) -> None:
    a, _b, use = nodes
    port = _free_port()
    out = _pair(a, use, label="mac", port=port)
    data = a.data()
    assert data["self_label"] == "mac" and data["bind_ip"] == "127.0.0.1" and data["https_port"] == port
    assert data["enabled"] is False and data["peers"] == {}
    assert type(data["created_at"]) is int
    assert data["tls_cert_path"] == "./peer-tls/peer.pem"
    key = a.dir / "peer-tls" / "peer.key"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600
    assert out["new_certificate"] == "new" and out["restarted"] is None and a.restarts() == 0
    assert out["days_left"] == 90
    assert pm.decode_code(out["code"]).cert_sha256 == out["fingerprint"]
    # Anyone can see the certificate before the handshake, so it names the address, not the label.
    cert = x509.load_pem_x509_certificate((a.dir / "peer-tls" / "peer.pem").read_bytes())
    assert cert.subject.rfc4514_string() == "CN=peer-mail-127.0.0.1"
    # The disabled file still loads, so an explicit AGENTSTACK_MAIL_PEER_CONFIG keeps Mail starting.
    assert load_peer_mail_config(a.config).enabled is False


def test_pair_again_reuses_the_certificate_and_settings(nodes) -> None:
    a, _b, use = nodes
    port = _free_port()
    first = _pair(a, use, label="mac", port=port)
    use(a)
    again = pm.pair(config=a.config)
    assert again["fingerprint"] == first["fingerprint"]
    assert again["new_certificate"] is None
    assert again["url"] == first["url"]
    assert again["code"] == first["code"]


def test_pair_needs_a_label_and_a_numeric_local_ip(nodes) -> None:
    a, _b, use = nodes
    use(a)
    with pytest.raises(pm.PairError, match="--label"):
        pm.pair(config=a.config, ip="127.0.0.1")
    with pytest.raises(pm.PairError, match="numeric IP"):
        pm.pair(config=a.config, label="mac", ip="mac.local")
    with pytest.raises(pm.PairError, match="numeric IP"):
        pm.pair(config=a.config, label="mac", ip="0.0.0.0")
    with pytest.raises(pm.PairError, match="not an address of this computer"):
        pm.pair(config=a.config, label="mac", ip="192.0.2.77")
    with pytest.raises(pm.PairError, match="Tailscale"):
        pm.pair(config=a.config, label="mac")
    assert not Path(a.config).exists()


def test_pair_ip_auto_reads_tailscale(nodes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, _b, use = nodes
    fake = tmp_path / "tailscale"
    fake.write_text('#!/bin/sh\n[ "$1 $2" = "ip -4" ] && echo 127.0.0.1\n', encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("AGENTSTACK_TAILSCALE", str(fake))
    use(a)
    out = pm.pair(config=a.config, label="mac", ip="auto", port=_free_port())
    assert a.data()["bind_ip"] == "127.0.0.1"
    assert out["url"].startswith("https://127.0.0.1:")


def test_pair_refuses_a_port_already_in_use(nodes) -> None:
    a, _b, use = nodes
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen(1)
        port = busy.getsockname()[1]
        with pytest.raises(pm.PairError, match="already in use"):
            _pair(a, use, label="mac", port=port)


def test_pair_renews_an_expiring_certificate_and_restarts_connected_mail(nodes) -> None:
    a, b, use = nodes
    out_a = _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, out_b["code"], restart=False)
    # Replace the certificate with one that ends in 5 days.
    cert, key = _cert(a.dir, "short", end_days=5)
    os.replace(cert, a.dir / "peer-tls" / "peer.pem")
    os.replace(key, a.dir / "peer-tls" / "peer.key")
    renewed = _pair(a, use)
    assert renewed["new_certificate"].startswith("expires in")
    assert renewed["fingerprint"] != out_a["fingerprint"]
    assert renewed["restarted"] is True and a.restarts() == 1
    assert renewed["rejoin_needed"] == ["wsl"]
    assert renewed["days_left"] == 90


def test_pair_restart_failure_puts_the_old_certificate_back(nodes) -> None:
    a, b, use = nodes
    first = _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, out_b["code"], restart=False)
    before = a.data()
    a.fail.write_text("1")
    with pytest.raises(pm.PairError, match="previous settings were put back"):
        _pair(a, use, renew=True)
    assert a.data() == before
    assert cert_sha256_fingerprint(a.dir / "peer-tls" / "peer.pem") == first["fingerprint"]
    assert a.restarts() == 2


# ---------------------------------------------------------------------------
# join
# ---------------------------------------------------------------------------


def test_join_adds_the_peer_keeps_others_and_restarts(nodes, tmp_path: Path) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    third = Node(tmp_path, "linux")
    out_c = _pair(third, use, label="linux", port=_free_port())

    res = _join(a, use, out_b["code"])
    assert res["changed"] is True and res["restarted"] is True and a.restarts() == 1
    assert res["reachable"]["ok"] is False  # nothing runs on wsl's port in this test
    _join(a, use, out_c["code"])
    data = a.data()
    assert data["enabled"] is True
    assert sorted(data["peers"]) == ["linux", "wsl"]
    assert data["peers"]["wsl"] == {
        "base_url": out_b["url"],
        "ca_cert_path": "./peer-tls/wsl.pem",
        "cert_sha256": out_b["fingerprint"],
    }
    cfg = load_peer_mail_config(a.config)
    assert cfg.peers["wsl"].cert_sha256 == out_b["fingerprint"]

    # The same code again changes nothing and does not restart Mail.
    again = _join(a, use, out_b["code"])
    assert again["changed"] is False and again["restarted"] is None and a.restarts() == 2


def test_join_replaces_a_renewed_peer_and_a_renamed_peer(nodes) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    first = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, first["code"], restart=False)

    renewed = _pair(b, use, renew=True, restart=False)
    res = _join(a, use, renewed["code"], restart=False)
    assert res["updated_from"] == pm.short_fingerprint(first["fingerprint"])
    assert a.data()["peers"]["wsl"]["cert_sha256"] == renewed["fingerprint"]

    renamed = _pair(b, use, label="win", restart=False)
    res = _join(a, use, renamed["code"], restart=False)
    assert res["renamed_from"] == ["wsl"]
    assert sorted(a.data()["peers"]) == ["win"]


def test_pair_new_label_restarts_connected_mail_without_a_new_certificate(nodes) -> None:
    a, b, use = nodes
    first = _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, out_b["code"], restart=False)
    renamed = _pair(a, use, label="macbook")
    assert renamed["new_certificate"] is None and renamed["fingerprint"] == first["fingerprint"]
    assert renamed["restarted"] is True and a.restarts() == 1
    assert renamed["rejoin_needed"] == []
    assert a.data()["self_label"] == "macbook"


def test_join_guards(nodes) -> None:
    a, b, use = nodes
    out_b = _pair(b, use, label="wsl", port=_free_port())
    use(a)
    with pytest.raises(pm.PairError, match="not paired yet"):
        pm.join(out_b["code"], config=a.config)

    port = _free_port()
    out_a = _pair(a, use, label="mac", port=port)
    before = a.data()
    with pytest.raises(pm.PairError, match="own code"):
        _join(a, use, out_a["code"])

    # The Mail loader refuses a peer named like this computer; join passes that on unchanged.
    same_name = _pair(b, use, label="mac", restart=False)
    with pytest.raises(pm.PairError, match="would not load.*cannot equal self_label"):
        _join(a, use, same_name["code"])
    assert a.data() == before and not (a.dir / "peer-tls" / "mac.pem").exists()

    # A computer named `peer` (any case) would land on this computer's own peer-tls/peer.pem.
    own_cert = (a.dir / "peer-tls" / "peer.pem").read_bytes()
    named_peer, _ = _cert(a.dir.parent, "named-peer")
    for label in ("peer", "Peer"):
        with pytest.raises(pm.PairError, match="overwrite this computer's own certificate"):
            _join(a, use, pm.encode_code(label, "127.0.0.1", _free_port(), named_peer))
    assert (a.dir / "peer-tls" / "peer.pem").read_bytes() == own_cert and a.data() == before

    # Without agentstack-mailctl, join stops before changing anything.
    (a.home / "bin" / "agentstack-mailctl").unlink()
    with pytest.raises(pm.PairError, match="Nothing was changed"):
        _join(a, use, pm.encode_code("wsl", "127.0.0.1", _free_port(), b.dir / "peer-tls" / "peer.pem"))
    assert a.data() == before
    assert not (a.dir / "peer-tls" / "wsl.pem").exists()


def test_join_restart_failure_rolls_back(nodes) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    before = a.data()
    a.fail.write_text("1")
    with pytest.raises(pm.PairError, match="previous settings were put back") as exc:
        _join(a, use, out_b["code"])
    assert "running with the previous settings" in str(exc.value)
    assert a.data() == before
    assert not (a.dir / "peer-tls" / "wsl.pem").exists()
    assert a.restarts() == 2


def test_join_refuses_settings_mail_would_not_load(nodes) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    data = a.data()
    data["peers"] = {"broken": {"base_url": "https://127.0.0.1:1", "ca_cert_path": "./missing.pem"}}
    Path(a.config).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(pm.PairError, match="would not load"):
        _join(a, use, out_b["code"])
    assert a.data() == data
    assert a.restarts() == 0


def test_join_checks_the_tls_files_mail_loads_at_start(nodes, tmp_path: Path) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    before = a.data()
    # A private key that does not belong to this computer's certificate stops the Mail server.
    _, stray_key = _cert(tmp_path, "stray")
    (a.dir / "peer-tls" / "peer.key").write_bytes(stray_key.read_bytes())
    with pytest.raises(pm.PairError, match="would not load"):
        _join(a, use, out_b["code"])
    assert a.data() == before
    assert not (a.dir / "peer-tls" / "wsl.pem").exists()
    assert a.restarts() == 0


# ---------------------------------------------------------------------------
# Reaching the other computer
# ---------------------------------------------------------------------------


def _config(cert: Path, key: Path, label: str, server_url: str, server_cert: Path) -> PeerMailConfig:
    return PeerMailConfig(
        enabled=True,
        self_label="me",
        bind_ip="127.0.0.1",
        https_port=0,
        tls_cert_path=cert,
        tls_key_path=key,
        peers={
            label: PeerEndpoint(
                label=label,
                base_url=server_url,
                ca_cert_path=str(server_cert),
                cert_sha256=cert_sha256_fingerprint(server_cert),
            )
        },
    )


def _server(tmp: Path, cert: Path, key: Path, trusted: list[tuple[str, Path]]) -> PeerMailHttpsServer:
    peers = [
        PeerEndpoint(label=name, base_url="https://127.0.0.1:1", ca_cert_path=str(p), cert_sha256=cert_sha256_fingerprint(p))
        for name, p in trusted
    ]
    return PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=0,
        cert_path=cert,
        key_path=key,
        peers=peers,
        on_deliver=lambda label, payload: (200, {}),
        on_agents=lambda label: (200, {"agents": [{"name": "Beta"}, {"name": "Gamma"}]}),
    )


def test_probe_reports_each_reason(tmp_path: Path) -> None:
    me_cert, me_key = _cert(tmp_path, "me")
    srv_cert, srv_key = _cert(tmp_path, "srv")
    other_cert, _ = _cert(tmp_path, "other")

    with _server(tmp_path, srv_cert, srv_key, [("me", me_cert)]) as srv:
        ok = pm.probe_peer(_config(me_cert, me_key, "srv", srv.base_url, srv_cert), "srv")
        assert ok.ok and ok.kind == "ok" and ok.agents == 2

        # The other computer presents a different certificate than the one joined.
        changed = pm.probe_peer(_config(me_cert, me_key, "srv", srv.base_url, other_cert), "srv")
        assert changed.kind == "cert_changed" and "pair" in changed.message

    # Listening, but it has not joined this computer yet.
    with _server(tmp_path, srv_cert, srv_key, [("other", other_cert)]) as srv:
        pending = pm.probe_peer(_config(me_cert, me_key, "srv", srv.base_url, srv_cert), "srv")
        assert pending.kind == "not_joined_yet" and pending.waitable

    old_cert, old_key = _cert(tmp_path, "old", start_days=-100, end_days=-1)
    with _server(tmp_path, old_cert, old_key, [("me", me_cert)]) as srv:
        expired = pm.probe_peer(_config(me_cert, me_key, "srv", srv.base_url, old_cert), "srv")
        assert expired.kind == "peer_cert_expired"

    closed = pm.probe_peer(_config(me_cert, me_key, "srv", f"https://127.0.0.1:{_free_port()}", srv_cert), "srv")
    assert closed.kind == "refused" and closed.waitable


def test_probe_recovers_tls_alert_after_broken_pipe_only_when_alert_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client
    import ssl

    me_cert, me_key = _cert(tmp_path, "me")
    srv_cert, srv_key = _cert(tmp_path, "srv")
    other_cert, _ = _cert(tmp_path, "other")

    def _run_case(recv_effect: object) -> pm.ProbeResult:
        with _server(tmp_path, srv_cert, srv_key, [("other", other_cert)]) as srv:
            cfg = _config(me_cert, me_key, "srv", srv.base_url, srv_cert)
            orig_request = http.client.HTTPSConnection.request

            def _broken_request(self: http.client.HTTPSConnection, *args: object, **kwargs: object) -> None:
                if self.sock is not None:
                    def _fake_recv(_n: int) -> bytes:
                        if isinstance(recv_effect, BaseException):
                            raise recv_effect
                        return bytes(recv_effect)

                    monkeypatch.setattr(self.sock, "recv", _fake_recv)
                raise BrokenPipeError(32, "Broken pipe")

            monkeypatch.setattr(http.client.HTTPSConnection, "request", _broken_request)
            try:
                return pm.probe_peer(cfg, "srv")
            finally:
                monkeypatch.setattr(http.client.HTTPSConnection, "request", orig_request)

    unknown_ca = ssl.SSLError(1, "[SSL: TLSV1_ALERT_UNKNOWN_CA] tlsv1 alert unknown ca")
    unknown_ca.reason = "TLSV1_ALERT_UNKNOWN_CA"
    pending = _run_case(unknown_ca)
    assert pending.kind == "not_joined_yet" and pending.waitable

    expired = ssl.SSLError(1, "[SSL: TLSV1_ALERT_CERTIFICATE_EXPIRED] tlsv1 alert certificate expired")
    expired.reason = "TLSV1_ALERT_CERTIFICATE_EXPIRED"
    own_expired = _run_case(expired)
    assert own_expired.kind == "own_cert_expired" and not own_expired.waitable

    eof = ssl.SSLEOFError(8, "EOF occurred in violation of protocol")
    eof.reason = "UNEXPECTED_EOF_WHILE_READING"
    assert _run_case(eof).kind == "error"
    assert _run_case(b"").kind == "error"
    assert _run_case(ConnectionResetError(104, "Connection reset by peer")).kind == "error"
    assert _run_case(TimeoutError("timed out")).kind == "error"


def test_probe_alert_read_respects_timeout_on_silent_peer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client
    import socket
    import time

    from agentstack_mail.peer_mail_https import _read_pending_tls_alert

    me_cert, me_key = _cert(tmp_path, "me")
    srv_cert, srv_key = _cert(tmp_path, "srv")
    silent_client, silent_peer = socket.socketpair()
    try:
        assert _read_pending_tls_alert(silent_client, 0.0) is None
        with _server(tmp_path, srv_cert, srv_key, [("me", me_cert)]) as srv:
            cfg = _config(me_cert, me_key, "srv", srv.base_url, srv_cert)

            def _broken_request(self: http.client.HTTPSConnection, *args: object, **kwargs: object) -> None:
                # Real TLS handshake and pin check already passed; swap in a silent open socket.
                self.sock = silent_client
                raise BrokenPipeError(32, "Broken pipe")

            monkeypatch.setattr(http.client.HTTPSConnection, "request", _broken_request)
            started = time.monotonic()
            result = pm.probe_peer(cfg, "srv", timeout=0.2)
            elapsed = time.monotonic() - started
        assert result.kind == "error" and not result.waitable
        assert 0.15 <= elapsed < 1.0
    finally:
        silent_client.close()
        silent_peer.close()


def test_probe_keeps_broken_pipe_during_getresponse_as_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import http.client

    me_cert, me_key = _cert(tmp_path, "me")
    srv_cert, srv_key = _cert(tmp_path, "srv")
    with _server(tmp_path, srv_cert, srv_key, [("me", me_cert)]) as srv:
        cfg = _config(me_cert, me_key, "srv", srv.base_url, srv_cert)

        def _broken_response(self: http.client.HTTPSConnection) -> object:
            raise BrokenPipeError(32, "Broken pipe")

        monkeypatch.setattr(http.client.HTTPSConnection, "getresponse", _broken_response)
        result = pm.probe_peer(cfg, "srv")
    assert result.kind == "error" and not result.waitable


def test_text_from_the_other_computer_cannot_drive_the_terminal() -> None:
    from agentstack_mail.peer_mail_https import PeerMailDeliveryError

    sent = "boom\x1b]0;owned\x07\x1b[2J\r\nnext‮line" + "x" * 500
    result = pm._classify(PeerMailDeliveryError("TEAPOT", sent, status=418), "wsl", "https://127.0.0.1:1")
    assert result.kind == "error"
    assert not any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 or c == "‮" for c in result.message)
    assert result.message.startswith("wsl: boom ]0;owned [2J next line")
    assert len(result.message) <= len("wsl: ") + 300


def test_wait_for_peer_returns_once_the_other_side_answers(tmp_path: Path) -> None:
    me_cert, me_key = _cert(tmp_path, "me")
    srv_cert, srv_key = _cert(tmp_path, "srv")
    port = _free_port()
    cfg = _config(me_cert, me_key, "srv", f"https://127.0.0.1:{port}", srv_cert)
    waits: list[str] = []
    server = PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=port,
        cert_path=srv_cert,
        key_path=srv_key,
        peers=[PeerEndpoint("me", "https://127.0.0.1:1", str(me_cert), cert_sha256_fingerprint(me_cert))],
        on_deliver=lambda label, payload: (200, {}),
        on_agents=lambda label: (200, {"agents": []}),
    )

    def start_later(result) -> None:
        waits.append(result.kind)
        server.start()

    try:
        result = pm.wait_for_peer(cfg, "srv", 20, on_wait=start_later)
    finally:
        server.stop()
    assert waits == ["refused"]
    assert result.ok


# ---------------------------------------------------------------------------
# status and the command line
# ---------------------------------------------------------------------------


def test_status_before_and_after_pairing(nodes) -> None:
    a, b, use = nodes
    use(a)
    assert pm.status(config=a.config)["configured"] is False
    _pair(a, use, label="mac", port=_free_port())
    out_b = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, out_b["code"], restart=False)
    report = pm.status(config=a.config, check=False)
    assert report["configured"] and report["enabled"] and report["label"] == "mac"
    assert report["peers"][0]["label"] == "wsl"
    assert report["peers"][0]["fingerprint_short"] == pm.short_fingerprint(out_b["fingerprint"])


def test_config_path_follows_the_mail_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG", raising=False)
    monkeypatch.setenv("AGENTSTACK_MAIL_DB", str(tmp_path / "mail" / "storage.sqlite3"))
    assert pm.resolve_config_path() == tmp_path / "mail" / "peer-mail.json"
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(tmp_path / "elsewhere.json"))
    assert pm.resolve_config_path() == tmp_path / "elsewhere.json"
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", "off")
    with pytest.raises(pm.PairError, match="turned off"):
        pm.resolve_config_path()
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG")
    monkeypatch.delenv("AGENTSTACK_MAIL_DB")
    with pytest.raises(pm.PairError, match="AGENTSTACK_MAIL_DB"):
        pm.resolve_config_path()


def test_cli_pair_and_join_output_and_exit_codes(nodes, capsys: pytest.CaptureFixture[str]) -> None:
    a, b, use = nodes
    use(a)
    assert peer_mail_cli.main(["pair", "--config", a.config, "--label", "mac", "--ip", "127.0.0.1", "--port", str(_free_port())]) == 0
    shown = capsys.readouterr().out
    # The code is shown on its own line, to be pasted at join's prompt rather than run as a shell line.
    code_a = next(ln for ln in shown.splitlines() if ln.startswith(pm.CODE_PREFIX))
    fp_a = pm.short_fingerprint(pm.decode_code(code_a).cert_sha256)
    assert f"Fingerprint:    {fp_a}" in shown
    assert "\n  ~/.agentstack/bin/agentstack-peer-mail join\n" in shown and "join '" not in shown

    use(b)
    assert peer_mail_cli.main(["pair", "--config", b.config, "--label", "wsl", "--ip", "127.0.0.1", "--port", str(_free_port()), "--json"]) == 0
    pair_b = json.loads(capsys.readouterr().out)
    code_b, fp_b = pair_b["code"], pair_b["fingerprint_short"]

    # With no terminal to ask in, join trusts nothing until the fingerprint is given.
    use(a)
    before = a.data()
    assert peer_mail_cli.main(["join", code_b, "--config", a.config, "--wait", "0"]) == 1
    assert "--fingerprint" in capsys.readouterr().err
    assert peer_mail_cli.main(["join", code_b, "--config", a.config, "--fingerprint", fp_a]) == 1
    assert "does not match" in capsys.readouterr().err
    assert a.data() == before and a.restarts() == 0

    rc = peer_mail_cli.main(["join", code_b, "--config", a.config, "--wait", "0", "--fingerprint", fp_b.lower()])
    out = capsys.readouterr().out
    assert rc == peer_mail_cli.EXIT_NOT_REACHABLE
    assert "Other computer: wsl" in out and "does not answer yet" in out and "status" in out

    assert peer_mail_cli.main(["join", "nonsense", "--config", a.config]) == 1
    assert "not a connection code" in capsys.readouterr().err

    assert peer_mail_cli.main(["status", "--config", a.config, "--no-check"]) == 0
    assert "wsl  https://127.0.0.1:" in capsys.readouterr().out


class _Tty:
    def isatty(self) -> bool:
        return True


def test_cli_join_asks_before_trusting_a_new_certificate(
    nodes, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b, use = nodes
    _pair(a, use, label="mac", port=_free_port())
    first_b = _pair(b, use, label="wsl", port=_free_port())
    _join(a, use, first_b["code"])
    use(b)
    renewed = pm.pair(config=b.config, renew=True)

    asked: list[str] = []
    answers = ["n", "y"]
    monkeypatch.setattr(sys, "stdin", _Tty())
    monkeypatch.setattr("builtins.input", lambda prompt="": (asked.append(prompt), answers.pop(0))[1])
    use(a)
    before = a.data()
    argv = ["join", renewed["code"], "--config", a.config, "--wait", "0"]
    assert peer_mail_cli.main(argv) == 1
    out, err = capsys.readouterr()
    assert f"This replaces wsl's current certificate ({first_b['fingerprint_short']})." in out
    assert f"Does {renewed['fingerprint_short']} match the Fingerprint on wsl's screen? [y/N]" in asked[0]
    assert "Not joined" in err and a.data() == before

    assert peer_mail_cli.main(argv) == peer_mail_cli.EXIT_NOT_REACHABLE
    assert a.data()["peers"]["wsl"]["cert_sha256"] == renewed["fingerprint"]

    # Already trusted: joining the same code again grants nothing new, so it does not ask.
    assert peer_mail_cli.main(argv) == peer_mail_cli.EXIT_NOT_REACHABLE
    assert len(asked) == 2


# ---------------------------------------------------------------------------
# Installed entry point and isolated harness
# ---------------------------------------------------------------------------


def test_wrapper_runs_the_mail_environment_copy(tmp_path: Path) -> None:
    home = tmp_path / "ags"
    (home / "bin").mkdir(parents=True)
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    target = venv_bin / "agentstack-peer-mail"
    target.write_text('#!/bin/sh\necho "args=$* db=$AGENTSTACK_MAIL_DB home=$AGENTSTACK_HOME"\n', encoding="utf-8")
    target.chmod(0o755)
    (venv_bin / "agentstack-enroll").write_text("", encoding="utf-8")
    (home / "env.sh").write_text(
        f"export AGENTSTACK_MAIL_ENROLL_BIN={venv_bin / 'agentstack-enroll'}\n"
        f"export AGENTSTACK_MAIL_DB={tmp_path / 'mail' / 'storage.sqlite3'}\n"
        f"export AGENTSTACK_PYTHON={sys.executable}\n",
        encoding="utf-8",
    )
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.peer-mail-pair",
    }
    done = subprocess.run(["bash", str(WRAPPER), "pair", "--label", "mac"], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == f"args=pair --label mac db={tmp_path / 'mail' / 'storage.sqlite3'} home={home}"

    (home / "env.sh").write_text("export AGENTSTACK_MAIL_DB=x\n", encoding="utf-8")
    missing = subprocess.run(["bash", str(WRAPPER), "status"], env=env, capture_output=True, text=True)
    assert missing.returncode == 1 and "agentstack-doctor" in missing.stderr


def test_installer_places_the_wrapper_on_path() -> None:
    text = (REPO_ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    assert 'cp "$REPO_ROOT/bin/agentstack-peer-mail" "$BIN_DIR/agentstack-peer-mail"' in text
    assert '"$BIN_DIR/agentstack-peer-mail"' in text.split('cp "$REPO_ROOT/bin/agentstack-peer-mail"', 1)[1].split("fi", 1)[0]


def _harness_env(tmp_path: Path) -> dict[str, str]:
    fake_home = tmp_path / "harness-home"
    fake_home.mkdir(exist_ok=True)
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(fake_home),
        "AGENTSTACK_PYTHON": sys.executable,
    }


def test_harness_servers_read_their_own_dashboard(tmp_path: Path) -> None:
    env = _harness_env(tmp_path)
    ports = [str(_free_port()) for _ in range(4)]
    done = subprocess.run(
        ["bash", str(HARNESS_SCRIPT), "init-pair", "--dir-a", str(tmp_path / "a"), "--dir-b", str(tmp_path / "b"),
         "--https-port-a", ports[0], "--mcp-port-a", ports[1], "--https-port-b", ports[2], "--mcp-port-b", ports[3]],
        env=env, capture_output=True, text=True,
    )
    assert done.returncode == 0, done.stderr
    urls = []
    for node in ("a", "b"):
        meta = json.loads((tmp_path / node / "meta.json").read_text(encoding="utf-8"))
        url = meta["dashboard_url"]
        assert url.startswith("http://127.0.0.1:")
        assert int(url.rsplit(":", 1)[1]) not in {8770, 8765, 8791, 18765, 18766, 18767, 8781, 9443}
        urls.append(url)
    assert urls[0] != urls[1]
    script = HARNESS_SCRIPT.read_text(encoding="utf-8")
    assert 'AGENTSTACK_DASHBOARD_URL="${dashboard_url}"' in script

    # A state dir from an older harness (no dashboard_url) is refused, not pointed at 8770.
    meta_path = tmp_path / "a" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    del meta["dashboard_url"]
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    refused = subprocess.run(
        ["bash", str(HARNESS_SCRIPT), "start", "--state-dir", str(tmp_path / "a")], env=env, capture_output=True, text=True
    )
    assert refused.returncode != 0 and "dashboard_url" in refused.stderr
    assert not (tmp_path / "a" / "server.pid").exists()

    for live in ("18766", "18767", "9443"):
        bad = subprocess.run(
            ["bash", str(HARNESS_SCRIPT), "init-pair", "--dir-a", str(tmp_path / f"x{live}"), "--dir-b", str(tmp_path / f"y{live}"),
             "--https-port-a", ports[0], "--mcp-port-a", ports[1], "--https-port-b", ports[2], "--mcp-port-b", ports[3],
             "--dashboard-port-a", live],
            env=env, capture_output=True, text=True,
        )
        assert bad.returncode != 0 and "live service port" in bad.stderr


@pytest.mark.skipif(
    os.environ.get("ORRERY_RUN_PEER_MAIL_LOOPBACK_E2E") != "1",
    reason="opt-in 2-server subprocess E2E (set ORRERY_RUN_PEER_MAIL_LOOPBACK_E2E=1)",
)
def test_isolated_pair_join_e2e(tmp_path: Path) -> None:
    res = subprocess.run(
        ["bash", str(HARNESS_SCRIPT), "self-test-pair-join"],
        env=_harness_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=110,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert json.loads(res.stdout) == {"ok": True, "self_test_pair_join": "passed"}
