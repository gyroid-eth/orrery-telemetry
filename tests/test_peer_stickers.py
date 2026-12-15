"""Real pinned TLS, a temporary receipt store, and no access to a live desktop."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json

from agentstack_mail import peer_stickers as stickers
from agentstack_mail.peer_mail import PeerDeliveryStore
from agentstack_mail.peer_mail_https import (
    PeerEndpoint, PeerMailHttpsClient, PeerMailHttpsServer, generate_self_signed_ip_cert,
)


def receiver(path):
    return NS(config=NS(sticker_sources={"lab.office", "linux"}), delivery_store=PeerDeliveryStore(path))


def test_sticker_skill_answer_reaches_headline_once(tmp_path, monkeypatch):
    skill = Path(__file__).resolve().parents[1] / "skills/sticker/SKILL.md"
    args = json.loads(skill.read_text(encoding="utf-8").split("```json\n")[1].split("```")[0])
    owner = NS(id=1, name="ExampleCurie")
    url = f"sqlite:///{tmp_path / 'answers.db'}"
    display = Mock(return_value="shown")
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    monkeypatch.setattr(stickers, "_display", display)
    for _ in range(2):
        assert stickers.send(None, owner, **args, database_url=url) == {"status": "shown"}
    display.assert_called_once_with(dict(id=args["request_id"], text=args["question"],
                                         detail=args["detail"]), agent=owner.name)


def test_two_pinned_senders(tmp_path, monkeypatch):
    shown = []
    monkeypatch.setattr(stickers, "_display", lambda item: shown.append(item) or "shown")
    store = receiver(tmp_path / "test.db")
    ip = "127.0.0.1"
    def cert(label):
        return generate_self_signed_ip_cert(tmp_path / (label + ".pem"), tmp_path / (label + ".key"),
                                           bind_ip=ip, common_name=label)

    def endpoint(label, c, url):
        return PeerEndpoint(label=label, base_url=url, ca_cert_path=c["cert_path"], cert_sha256=c["cert_sha256"])

    mac = cert("desktop")
    sources = {label: cert(label) for label in store.config.sticker_sources}
    with PeerMailHttpsServer(bind_ip=ip, port=0, cert_path=mac["cert_path"], key_path=mac["key_path"],
                             peers=[endpoint(k, c, "https://127.0.0.1:443") for k, c in sources.items()],
                             on_deliver=lambda label, data: stickers.receive(store, label, data)) as server:
        for label, c in sources.items():
            client = PeerMailHttpsClient(cert_path=c["cert_path"], key_path=c["key_path"],
                                         peers=[endpoint("desktop", mac, server.base_url)])
            runtime = NS(config=NS(sticker_target="desktop"), client=client)
            def send(question):
                return stickers.send(runtime, NS(id=12, name="ExampleCurie"), "r1", question, "Details")
            assert send("A or B?") == send("A or B?") == {"status": "shown"}
            assert send("Another?") == {"status": "id_conflict"}
    assert len(shown) == 2
    assert {x["forwardedFrom"] for x in shown} == {"ExampleCurie@lab.office", "ExampleCurie@linux"}


def test_fail_closed_with_concurrent_retry_and_restart(tmp_path, monkeypatch):
    display = Mock(return_value="shown")
    monkeypatch.setattr(stickers, "_display", display)
    db = tmp_path / "test.db"
    runtime = receiver(db)
    data = dict(kind=stickers.KIND, sender="Alpha", id=1, request="a", question="Proceed?", detail=None)
    def receive(runtime, peer="linux", **fields):
        return stickers.receive(runtime, peer, dict(data, **fields))[1]["status"]
    assert receive(runtime, "unknown") == "disabled"
    for extra in (dict(sender="Beta@third"), dict(id=True), dict(question="x\nY"), dict(detail="\u202e"),
                  dict(file="/etc/passwd"), dict(forwardedFrom="Beta"), dict(eventID="3"), dict(question="x"*121)):
        assert receive(runtime, **extra) == "invalid"
    assert not display.called
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert set(pool.map(receive, [runtime, receiver(db)])) <= {"shown", "unconfirmed"}
    assert receive(receiver(db)) == "shown"
    assert display.call_count == 1
    display.return_value = "app_offline"
    for n in range(5):
        assert receive(runtime, request=f"b{n}") == "app_offline"
    assert receive(runtime, request="limit") == "rate_limited"
    assert display.call_count == 6


def test_local_display_without_pairing_uses_verified_owner_once(tmp_path, monkeypatch):
    run = Mock(return_value=NS(returncode=0, stdout=b'{"status":"shown","ids":["a"]}'))
    monkeypatch.setattr(stickers.subprocess, "run", run)
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    owner = NS(id=1, name="ExampleCurie")
    url = f"sqlite:///{tmp_path / 'local.db'}"
    def send(question="Publish?"):
        return stickers.send(None, owner, "a", question, None, database_url=url)["status"]

    assert send() == send() == "shown"
    assert send("Different") == "id_conflict"
    assert send("bad\nline") == "invalid"
    assert run.call_count == 1
    assert run.call_args.args[0] == [str(stickers.HELPER), "stickers"]
    env = run.call_args.kwargs["env"]
    assert set(env) == {"HOME", "PATH", "AGENT_NAME"} and env["AGENT_NAME"] == owner.name
    assert json.loads(run.call_args.kwargs["input"])["items"] == [dict(id="a", text="Publish?", detail=None)]
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    assert send() == "unconfigured" and run.call_count == 1


def test_helper_accepts_only_matching_ack_and_inherits_no_credentials(monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    run = Mock(return_value=NS(returncode=0, stdout=b'{"status":"shown","ids":["a"]}'))
    monkeypatch.setattr(stickers.subprocess, "run", run)
    item = dict(id="a", text="?", detail=None, forwardedFrom="A@laptop")
    assert stickers._display(item) == "shown"
    assert run.call_args.args[0] == [str(stickers.HELPER), "peer-stickers"]
    assert set(run.call_args.kwargs["env"]) == {"HOME", "PATH"}
    assert json.loads(run.call_args.kwargs["input"])["items"] == [item]
    run.return_value = NS(returncode=0, stdout=b'{"status":"shown","ids":["b"]}')
    assert stickers._display(item) == "unconfirmed"
    run.return_value = NS(returncode=1, stderr=b"ORRERY offline")
    assert stickers._display(item) == "app_offline"
    run.side_effect = FileNotFoundError()
    assert stickers._display(item) == "helper_unavailable"
