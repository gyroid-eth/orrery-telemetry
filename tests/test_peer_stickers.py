"""Real pinned TLS, a temporary receipt store, and no access to a live desktop."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import hashlib
import hmac
import json
import os
import socket
import sqlite3
import threading
import time
import pytest

from agentstack_mail import peer_stickers as stickers
from agentstack_mail.peer_mail import PeerDeliveryStore, load_peer_mail_config
from agentstack_mail.peer_mail_https import (
    PeerEndpoint, PeerMailHttpsClient, PeerMailHttpsServer, generate_self_signed_ip_cert,
)


@pytest.fixture(autouse=True)
def isolated_bridge_home(tmp_path, monkeypatch):
    # Simulated Mac receivers must never discover a developer's running cockpit.
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))


def receiver(path):
    return NS(config=NS(sticker_sources={"lab.office", "linux"}), delivery_store=PeerDeliveryStore(path))


@pytest.mark.parametrize("idle, expected", [
    (0, {"remote"}), (5, {"local"}), (2, {"local", "remote", "other"}),
    (None, {"local", "remote", "other"}), (False, {"local", "remote", "other"}),
    ("legacy", {"local", "remote", "other"}), ("offline", {"local"}),
])
def test_active_screen_and_retry(tmp_path, monkeypatch, idle, expected):
    shown = []
    def deliver(peer, data, **kwargs):
        assert peer != "excluded"
        if data == stickers.PROBE:
            assert "deadline" in kwargs
            if peer == "other":
                return {"idle_seconds": 12}
            if idle == "legacy":
                return {"status": "invalid"}
            if idle == "offline":
                raise stickers.PeerMailDeliveryError("offline", "offline")
            return {"idle_seconds": idle}
        assert "file" not in data and data["sender"] == "Alpha"
        shown.append(peer)
        return {"status": "shown"}

    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 2})
    monkeypatch.setattr(stickers, "_local", lambda *args: shown.append("local") or {"status": "shown"})
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.peers = ["remote", "other", "excluded"]
    runtime.config.sticker_targets = ("@self", "remote", "other")
    runtime.client = NS(deliver=deliver)
    args = (runtime, NS(id=1, name="Alpha"), "one", "Proceed?", None)
    assert stickers.send(*args) == {"status": "shown"}
    monkeypatch.setattr(stickers, "_screen", Mock(side_effect=AssertionError))
    assert stickers.send(*args) == {"status": "shown"}
    assert sorted(shown) == sorted(expected)


def test_targets_are_explicit_and_unambiguous(tmp_path):
    ip = socket.gethostbyname("localhost")
    cert = generate_self_signed_ip_cert(tmp_path / "a.crt", tmp_path / "a.key", bind_ip=ip)
    config = dict(self_label="sender", bind_ip=ip, https_port=0, tls_cert_path=cert["cert_path"],
                  tls_key_path=cert["key_path"], peers={"desktop": dict(base_url=f"https://{ip}",
                                                                       ca_cert_path=cert["cert_path"])})
    path = tmp_path / "peer-mail.json"

    def load(**fields):
        path.write_text(json.dumps(dict(config, **fields)), encoding="utf-8")
        return load_peer_mail_config(path)

    assert load().sticker_targets == ()
    assert load(sticker_targets=["@self", "desktop"]).sticker_targets == ("@self", "desktop")
    for invalid in ([], None, "desktop", ["unknown"], ["desktop", "desktop"], [1]):
        with pytest.raises(ValueError, match="sticker_targets"):
            load(sticker_targets=invalid)
    with pytest.raises(ValueError, match="sticker_targets"):
        load(sticker_targets=["@self"], sticker_target="desktop")


def test_legacy_routes_do_not_probe_or_start_workers(monkeypatch):
    monkeypatch.setattr(stickers, "ThreadPoolExecutor", Mock(side_effect=AssertionError))
    monkeypatch.setattr(stickers, "_local", Mock(return_value={"status": "shown"}))
    runtime = NS(config=NS(sticker_targets=(), sticker_target=None, peers=["desktop", "excluded"]), client=Mock())
    args = (runtime, NS(id=1, name="Alpha"), "one", "Proceed?", None)
    assert stickers.send(*args)["status"] == "shown"
    runtime.client.deliver.assert_not_called()
    runtime.config.sticker_target = "desktop"
    runtime.client.deliver.return_value = {"status": "shown"}
    assert stickers.send(*args)["status"] == "shown"
    runtime.client.deliver.assert_called_once()
    peer, data = runtime.client.deliver.call_args.args
    assert peer == "desktop" and data["question"] == "Proceed?"


def test_outbound_limit_precedes_probe(tmp_path):
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.sticker_targets = ("remote",)
    runtime.client = Mock()
    runtime.client.deliver.side_effect = [{"idle_seconds": 0}, {"status": "shown"}] * 6
    for n in range(7):
        result = stickers.send(runtime, NS(id=1, name="Alpha"), str(n), "Proceed?", None)
        assert result["status"] == ("shown" if n < 6 else "rate_limited")
    assert runtime.client.deliver.call_count == 12


def test_deadline_does_not_wait_or_launch_fallback(tmp_path, monkeypatch):
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.sticker_targets = ("@self", "remote")
    monkeypatch.setattr(stickers, "ROUTE_TIMEOUT", 0.2)
    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 4})
    local = Mock(side_effect=AssertionError)
    monkeypatch.setattr(stickers, "_local", local)
    release = threading.Event()
    finished = threading.Event()
    deadlines = []

    def deliver(peer, data, *, deadline):
        deadlines.append(deadline)
        if data == stickers.PROBE:
            return {"idle_seconds": 0}
        release.wait(2)
        finished.set()
        return {"status": "app_offline"}

    runtime.client = NS(deliver=deliver)
    try:
        result = stickers.send(runtime, NS(id=1, name="Alpha"), "one", "Proceed?", None)
        assert result == {"status": "unconfirmed"} and not finished.is_set()
        assert len(deadlines) == 2 and deadlines[0] == deadlines[1]
    finally:
        release.set()
    assert finished.wait(1)
    local.assert_not_called()


def test_mac_visibility_and_unknown_input(monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    monkeypatch.setattr(stickers, "HELPER", Mock())
    monkeypatch.setattr(stickers, "_app_socket", lambda: True)
    graphics = Mock()
    graphics.CGDisplayIsActive.return_value = 0
    monkeypatch.setattr(stickers, "ctypes", NS(CDLL=lambda path: graphics, c_void_p=None, c_uint32=None,
                                             c_int32=None, c_double=None))
    assert stickers._screen() == {"status": "app_offline"}
    graphics.CGDisplayIsActive.return_value = 1
    graphics.CGDisplayIsAsleep.return_value = 1
    assert stickers._screen() == {"status": "app_offline"}
    monkeypatch.setattr(stickers, "_console_visible", lambda graphics: True)
    graphics.CGEventSourceSecondsSinceLastEventType.return_value = float("nan")
    assert stickers._screen() == {"idle_seconds": None}


def test_winner_disappears_after_probe(tmp_path, monkeypatch):
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.peers = ["remote", "excluded"]
    runtime.config.sticker_targets = ("@self", "remote")
    runtime.client = Mock()
    runtime.client.deliver.side_effect = [{"idle_seconds": 0}, {"status": "app_offline"}]
    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 3})
    local = Mock(return_value={"status": "shown"})
    monkeypatch.setattr(stickers, "_local", local)
    assert stickers.send(runtime, NS(id=1, name="Alpha"), "one", "Proceed?", None) == {"status": "shown"}
    local.assert_called_once()
    assert [call.args[0] for call in runtime.client.deliver.call_args_list] == ["remote", "remote"]


def test_unconfirmed_winner_does_not_send_to_another_screen(tmp_path, monkeypatch):
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.sticker_targets = ("@self", "remote")
    runtime.client = Mock()
    runtime.client.deliver.side_effect = [{"idle_seconds": 0}, {"status": "unconfirmed"}]
    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 3})
    local = Mock(return_value={"status": "shown"})
    monkeypatch.setattr(stickers, "_local", local)
    args = (runtime, NS(id=1, name="Alpha"), "one", "Proceed?", None)
    assert stickers.send(*args) == stickers.send(*args) == {"status": "unconfirmed"}
    probe, delivery = runtime.client.deliver.call_args_list
    assert probe.args == ("remote", stickers.PROBE)
    assert delivery.args[0] == "remote" and delivery.args[1]["request"] == "one"
    local.assert_not_called()


def test_probe_requires_permission_and_exact_shape(tmp_path, monkeypatch):
    runtime = receiver(tmp_path / "screen.db")
    stickers._cached_screen.cache_clear()
    monkeypatch.setattr(stickers, "time", NS(monotonic=lambda: 42.5))
    screen = Mock(return_value={"idle_seconds": 3})
    monkeypatch.setattr(stickers, "_screen", screen)
    assert stickers.receive(runtime, "other", stickers.PROBE)[1] == {"status": "disabled"}
    assert stickers.receive(runtime, "linux", dict(stickers.PROBE, file="x"))[1] == {"status": "invalid"}
    screen.assert_not_called()
    assert stickers.receive(runtime, "linux", stickers.PROBE)[1] == {"idle_seconds": 3}
    assert stickers.receive(runtime, "linux", stickers.PROBE)[1] == {"idle_seconds": 3}
    screen.assert_called_once_with(43.3)
    stickers._cached_screen.cache_clear()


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
    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 1})
    monkeypatch.setattr(stickers, "_local", lambda *args: {"status": "app_offline"})
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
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
            runtime = NS(config=NS(sticker_targets=("@self", "desktop")), client=client,
                         delivery_store=PeerDeliveryStore(tmp_path / (label + ".db")))
            def send(question):
                return stickers.send(runtime, NS(id=12, name="ExampleCurie"), "r1", question, "Details")
            assert send("A or B?") == send("A or B?") == {"status": "shown"}
            assert send("Another?") == {"status": "id_conflict"}
    assert len(shown) == 2
    assert {x["forwardedFrom"] for x in shown} == {"ExampleCurie@lab.office", "ExampleCurie@linux"}


def test_fail_closed_with_concurrent_retry_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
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
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))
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


def test_verified_local_file_and_color_are_included_in_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    display = Mock(return_value="shown")
    monkeypatch.setattr(stickers, "_display", display)
    owner = NS(id=1, name="Alpha")
    url = f"sqlite:///{tmp_path / 'local.db'}"
    path = tmp_path / "draft.png"
    path.write_bytes(b"draft")

    def send(file, color="blue", request="a"):
        return stickers.send(None, owner, request, "Review?", "Draft", database_url=url,
                             file=str(file), color=color)["status"]

    assert send(path) == "shown"
    display.assert_called_once_with(dict(id="a", text="Review?", detail="Draft",
                                         file=str(path), color="blue"), agent=owner.name)
    link = tmp_path / "link.png"
    link.symlink_to(path)
    assert send(link) == send(path, "mint") == "id_conflict"
    for index, unavailable in enumerate((link, tmp_path, tmp_path / "missing.png")):
        assert send(unavailable, request=f"b{index}") == "shown"
        item = display.call_args.args[0]
        assert "file" not in item and item["detail"] == "Local file missing or unreadable. Draft"
    path.unlink()
    assert send(path) == "shown"
    assert display.call_count == 4


def test_path_rejections_and_peer_fallback_never_echo_or_probe(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    monkeypatch.setattr(stickers, "show_files_result", Mock(side_effect=AssertionError))
    display = Mock(return_value="shown")
    monkeypatch.setattr(stickers, "_display", display)
    remote = receiver(tmp_path / "peer.db")
    client = Mock()
    client.deliver.side_effect = lambda _, data, **kw: (
        {"idle_seconds": 0} if data == stickers.PROBE else stickers.receive(remote, "linux", data)[1])
    monkeypatch.setattr(stickers, "_screen", lambda deadline=None: {"idle_seconds": 10})
    runtime = NS(config=NS(sticker_targets=("@self", "desktop")), client=client, delivery_store=PeerDeliveryStore(tmp_path / "local.db"))
    owner = NS(id=1, name="Alpha")

    def send(file):
        return stickers.send(runtime, owner, "r", "Check?", "d" * 240, file=file, color="coral")

    for path in ("", "relative", "~/local", "file:///draft", "//share/p", "/net/p",
                 "/Volumes/p", "/Network/p", "/a/../b", "/./a", "/bad\n", "/bad\u202e", "/" + "a"*1024):
        assert send(path) == {"status": "invalid"}
    client.deliver.assert_not_called()
    assert send("/work/private.png") == {"status": "shown"}
    data = client.deliver.call_args.args[1]
    assert "file" not in data and "private" not in json.dumps(data)
    item = display.call_args.args[0]
    assert "file" not in item and item["color"] == "coral"
    assert len(item["detail"]) == 240 and item["detail"].startswith(
        "[Answer in Reader or phone stickers] [Open the attachment in phone stickers too] d")
    assert stickers.send(runtime, owner, "ja", "確認しますか？", None, file="/work/private.png") == {"status": "shown"}
    assert display.call_args.args[0]["detail"] == "［返事は Reader かスマホの付箋で］ ［添付はスマホの付箋でも開けます］"
    for extra in (dict(file="/work/file"), dict(color="amber"), dict(reply="Other")):
        assert stickers.receive(remote, "linux", dict(data, **extra))[1] == {"status": "invalid"}


def test_a_notice_shortens_the_words_before_the_choices_never_the_choices():
    notice = "[Answer in Reader or phone stickers]"
    pick = "Pick one: Merge it now | Wait until Friday"
    kept = stickers._with_notice("why " * 45 + pick, notice)
    assert len(kept) <= 240 and kept.startswith(notice + " why ") and kept.endswith("… " + pick)
    japanese = "Pick one：今すぐ入れる｜金曜まで待つ"
    kept = stickers._with_notice("大丈夫です。" * 38 + japanese, notice)
    assert len(kept) <= 240 and kept.startswith(notice + " 大丈夫です。") and kept.endswith("… " + japanese)
    # Choices that leave no room for the notice arrive whole, without it.
    full = "Pick any: " + " | ".join(c * 43 for c in "abcde")
    assert len(full) <= 240 and stickers._with_notice(full, notice) == full
    # Anything else is cut at the end, as before.
    for text in ("d" * 240, "Pick one: " + "d" * 230, "a | b " * 40):
        cut = stickers._with_notice(text, notice)
        assert len(cut) == 240 and cut.endswith("…")


def test_unusable_words_come_back_with_a_reason():
    owner = NS(id=1, name="Alpha")
    for question, detail in (("Which?", "Pick one:\nA | B"), ("Which?", "d" * 241), ("q" * 121, None)):
        result = stickers.send(None, owner, "r", question, detail)
        assert result["status"] == "invalid" and "one plain line" in result["reason"]


def test_windows_bridge_gets_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    _, url = mail_db(tmp_path)
    with FakeBridge([{"status": "shown"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.send(None, NS(id=1, name="Alpha"), "a", "Review?", "Draft",
                             file="/work/plan.md", color="mint", database_url=url) == {"status": "shown"}
        [request] = bridge.requests
        assert request["body"]["file"] == "/work/plan.md" and request["body"]["detail"] == "Color: mint. Draft"


def test_an_older_windows_bridge_gets_the_notice_instead_of_the_file(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    _, url = mail_db(tmp_path)
    with FakeBridge([{"status": "invalid"}, {"status": "shown"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.send(None, NS(id=1, name="Alpha"), "a", "Review?", "Draft",
                             file="/work/private.png", color="mint", database_url=url) == {"status": "shown"}
        assert len(bridge.requests) == 2
        body = bridge.requests[1]["body"]
        assert "file" not in body and "color" not in body and "private" not in json.dumps(body)
        assert body["detail"] == "Windows stickers cannot open files. Color: mint. Draft"
        mac = body.pop("mac")
        assert mac == hmac.new(bytes.fromhex("ab" * 32), canonical(body), hashlib.sha256).hexdigest()


def test_mac_display_keeps_seconds_and_windows_bridge_omits_it(monkeypatch, tmp_path):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    run = Mock(return_value=NS(returncode=0, stdout=b'{"status":"shown","ids":["a"]}'))
    monkeypatch.setattr(stickers.subprocess, "run", run)
    item = dict(id="a", text="Publish?", detail=None)
    assert stickers._display(item) == "shown"
    request = json.loads(run.call_args.kwargs["input"])
    assert request == {"display": 0, "seconds": 600, "items": [item]}

    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    owner = NS(id=7, name="Alpha")
    _, url = mail_db(tmp_path)
    with FakeBridge([{"status": "shown"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.send(None, owner, "r1", "Publish?", None, database_url=url) == {"status": "shown"}
        body = bridge.requests[0]["body"]
        assert "seconds" not in body and "expiresAt" not in body
        assert body["question"] == "Publish?" and body["detail"] is None


class FakeBridge:
    """A local sticker receiver; never touches a live backend."""

    def __init__(self, responses=None, delay=0.0, port=0, before_reply=None):
        self.requests = []
        self.responses = list(responses or [{"status": "shown"}])
        self.delay = delay
        self._lock = threading.Lock()
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length)
                with outer._lock:
                    outer.requests.append({
                        "path": self.path, "headers": self.headers, "raw": raw,
                        "body": json.loads(raw),
                    })
                    response = outer.responses[min(len(outer.requests) - 1, len(outer.responses) - 1)]
                if outer.delay:
                    time.sleep(outer.delay)
                if isinstance(response, tuple):
                    code, body = response
                else:
                    code, body = 200, json.dumps(response).encode()
                try:
                    if before_reply:
                        before_reply(self)
                        return
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}/telemetry/sticker/display"


def install_bridge(tmp_path, monkeypatch, url, *, generation="gen-1", secret="ab" * 32, mode=0o600):
    home = tmp_path / "home"
    runtime = home / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    home.chmod(0o700)
    runtime.chmod(0o700)
    monkeypatch.setenv("AGENTSTACK_HOME", str(home))
    path = runtime / "sticker-bridge.json"
    path.write_text(json.dumps({"version": 1, "generation": generation, "secret": secret, "url": url}),
                    encoding="utf-8")
    path.chmod(mode)
    return path


def test_signed_windows_probe_selects_only_active_screens(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    runtime = receiver(tmp_path / "sender.db")
    runtime.config.sticker_targets = ("@self", "remote")
    shown = []
    def deliver(peer, data, **kwargs):
        if data == stickers.PROBE:
            return {"idle_seconds": 3}
        shown.append(peer)
        return {"status": "shown"}

    runtime.client = NS(deliver=deliver)
    monkeypatch.setattr(stickers, "_local", lambda *args: shown.append("local") or {"status": "shown"})
    cases = [
        ({"idle_seconds": 1.5}, ["local"]),
        ({"idle_seconds": 6}, ["remote"]),
        ({"status": "app_offline"}, ["remote"]),
        ({"status": "disabled"}, ["remote"]),
        ({"status": "invalid"}, ["local", "remote"]),
        ({"idle_seconds": None}, ["local", "remote"]),
    ]
    with FakeBridge([response for response, _ in cases]) as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url)
        desc = json.loads(path.read_text())
        before = int(time.time())
        for index, (_, expected) in enumerate(cases):
            shown.clear()
            result = stickers.send(runtime, NS(id=1, name="Alpha"), str(index), "Proceed?", None)
            assert result == {"status": "shown"}
            assert sorted(shown) == expected
        assert len(bridge.requests) == len(cases)
        nonces = set()
        for request in bridge.requests:
            assert request["path"] == stickers.BRIDGE_ENDPOINT
            body = request["body"].copy()
            signature = body.pop("mac")
            assert body.keys() == {"version", "kind", "generation", "nonce", "expires"}
            assert body["version"] == 1 and body["kind"] == "sticker-probe-v1"
            assert body["generation"] == desc["generation"]
            assert before + 5 <= body["expires"] <= int(time.time()) + 5
            assert len(body["nonce"]) == 32 and int(body["nonce"], 16) >= 0
            nonces.add(body["nonce"])
            expected = hmac.new(bytes.fromhex(desc["secret"]), canonical(body), hashlib.sha256).hexdigest()
            assert hmac.compare_digest(signature, expected)
        assert len(nonces) == len(cases)


def test_concurrent_peer_probes_do_not_hold_cache_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    runtime = receiver(tmp_path / "sender.db")
    rendezvous = threading.Barrier(2, timeout=0.6)

    def reply(handler):
        rendezvous.wait()
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b'{"idle_seconds":2}')

    stickers._cached_screen.cache_clear()
    with FakeBridge(before_reply=reply) as bridge, ThreadPoolExecutor(max_workers=2) as pool:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        jobs = [pool.submit(stickers.receive, runtime, peer, stickers.PROBE)
                for peer in runtime.config.sticker_sources]
        assert [job.result() for job in jobs] == [(200, {"idle_seconds": 2})] * 2
        assert len(bridge.requests) == 2
    stickers._cached_screen.cache_clear()


@pytest.mark.parametrize("header", [True, False])
def test_fragmented_probe_obeys_total_deadline(tmp_path, monkeypatch, header):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))

    def reply(handler):
        head = b"HTTP/1.0 200 OK\r\n"
        body = b'{"idle_seconds":1}'
        if not header:
            handler.wfile.write(head + b"\r\n")
        for part in ((head, b"X-Test: ", b"a", b"b", b"c", b"\r\n\r\n" + body) if header
                     else (body[:1], body[1:2], body[2:3], body[3:4], body[4:5], body[5:])):
            handler.wfile.write(part)
            time.sleep(0.08)

    with FakeBridge(before_reply=reply) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        start = time.monotonic()
        assert stickers._screen(start + 0.16) == {"status": "app_offline"}
        assert time.monotonic() - start < 0.33


def test_windows_probe_tick_limit_before_truncation(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    with FakeBridge([{"idle_seconds": 4294967.295}, {"idle_seconds": 4294967.296}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers._screen() == {"idle_seconds": 4294967}
        assert stickers._screen() == {"status": "app_offline"}


def test_windows_probe_bad_response_and_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    offline = {"status": "app_offline"}
    malformed = [{"idle_seconds": True}, {"idle_seconds": -1}, {"idle_seconds": 2, "extra": 0},
                 (200, b"bad"), (500, b"{}")]
    with FakeBridge(malformed) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers._screen(time.monotonic() - 1) == offline
        assert not bridge.requests
        for _ in malformed:
            assert stickers._screen() == offline
        bridge.delay = 0.4
        bridge.responses.append({"idle_seconds": 1})
        start = time.monotonic()
        assert stickers._screen(start + 0.08) == offline
        assert time.monotonic() - start < 0.35
        assert len(bridge.requests) == len(malformed) + 1
    assert stickers._screen() == offline


def mail_db(tmp_path, instance_id="inst-0001"):
    path = tmp_path / "windows.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO mail_instances VALUES (1, ?)", (instance_id,))
    return path, f"sqlite:///{path}"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def test_windows_bridge_missing_is_unconfigured_and_keeps_request_open(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "home"))
    owner = NS(id=7, name="Alpha")
    db, url = mail_db(tmp_path)
    assert stickers.send(None, owner, "r1", "Proceed?", None, database_url=url) == {"status": "unconfigured"}
    with FakeBridge([{"status": "shown"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.send(None, owner, "r1", "Proceed?", None, database_url=url) == {"status": "shown"}
        assert len(bridge.requests) == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM peer_stickers").fetchone()[0] == 1


def test_windows_bridge_delivers_signed_once_and_reports_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    owner = NS(id=7, name="Alpha")
    db, url = mail_db(tmp_path)
    with FakeBridge([{"status": "shown"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url, generation="gen-1")
        sent = stickers.send(None, owner, "r1", "A or B?", "Details", database_url=url)
        assert sent == {"status": "shown"}
        assert len(bridge.requests) == 1
        request = bridge.requests[0]
        assert request["path"] == "/telemetry/sticker/display"
        assert request["headers"].get_content_type() == "application/json"
        body = request["body"]
        assert body.keys() == {"version", "generation", "nonce", "expires", "sender", "request",
                              "question", "detail", "mac"}
        assert body["version"] == 1 and body["generation"] == "gen-1"
        assert body["sender"] == {"name": "Alpha", "id": 7, "instance": "inst-0001"}
        assert (body["request"], body["question"], body["detail"]) == ("r1", "A or B?", "Details")
        assert len(body["nonce"]) == 32 and int(body["nonce"], 16) >= 0
        now = int(time.time())
        assert now <= body["expires"] <= now + 6
        mac_input = {k: v for k, v in body.items() if k != "mac"}
        expected = hmac.new(bytes.fromhex("ab" * 32), canonical(mac_input), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(body["mac"], expected)

        # Same request and content replays the stored receipt without a second POST.
        assert stickers.send(None, owner, "r1", "A or B?", "Details", database_url=url) == {"status": "shown"}
        assert stickers.send(None, owner, "r1", "Different?", "Details", database_url=url) == {"status": "id_conflict"}
        assert len(bridge.requests) == 1

        # A fresh request gets a fresh nonce and keeps the bridge's verdict.
        assert stickers.send(None, owner, "r2", "Second?", None, database_url=url) == {"status": "shown"}
        assert len(bridge.requests) == 2
        assert bridge.requests[1]["body"]["nonce"] != body["nonce"]
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT request, status FROM peer_stickers ORDER BY request").fetchall()
        assert rows == [("r1", "shown"), ("r2", "shown")]


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_bridge_rejects_fifo_without_waiting_for_writer(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    runtime = receiver(tmp_path / "receiver.db")
    path = install_bridge(tmp_path, monkeypatch, "unused")
    path.unlink()
    os.mkfifo(path, 0o600)
    real_open = os.open

    def checked_open(name, flags, *args, **kwargs):
        if name == path:
            # Fail immediately instead of hanging the test if the flag regresses.
            assert flags & os.O_NONBLOCK
        return real_open(name, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", checked_open)
    data = dict(kind=stickers.KIND, sender="Alpha", id=7, request="r1", question="Review?", detail=None)
    assert stickers.receive(runtime, "linux", data)[1] == {"status": "disabled"}


@pytest.mark.parametrize("level", [0, 1], ids=["runtime", "home"])
@pytest.mark.parametrize("mode", [0o720, 0o702], ids=["group", "other"])
def test_bridge_rejects_writable_directories(tmp_path, monkeypatch, level, mode):
    path = install_bridge(tmp_path, monkeypatch, "unused")
    path.unlink()
    assert stickers._load_bridge() == ("missing", None)
    path.parents[level].chmod(mode)
    # An unsafe directory must not enable the missing-descriptor fallback.
    assert stickers._load_bridge() == ("invalid", None)


def test_windows_bridge_fails_closed_on_unsafe_descriptor(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    owner = NS(id=7, name="Alpha")
    db, url = mail_db(tmp_path)
    with FakeBridge([{"status": "shown"}]) as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url)
        target = path.with_name("target.json")
        target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
        target.chmod(0o600)
        path.unlink()
        path.symlink_to(target)
        assert stickers.send(None, owner, "r1", "Q?", None, database_url=url) == {"status": "disabled"}

        path.unlink()
        install_bridge(tmp_path, monkeypatch, bridge.url, mode=0o644)
        assert stickers.send(None, owner, "r1", "Q?", None, database_url=url) == {"status": "disabled"}

        for desc in (
            {"version": 1, "generation": "g", "secret": "ab" * 32,
             "url": "http://192.0.2.1:1/telemetry/sticker/display"},
            {"version": 1, "generation": "g", "secret": "ab" * 32, "url": "http://127.0.0.1:1/other"},
            {"version": 2, "generation": "g", "secret": "ab" * 32, "url": bridge.url},
            {"version": 1, "generation": "g", "secret": "ab" * 32, "url": bridge.url, "extra": 1},
            {"version": 1, "generation": "g", "secret": "zz", "url": bridge.url},
        ):
            path.write_text(json.dumps(desc), encoding="utf-8")
            path.chmod(0o600)
            assert stickers.send(None, owner, "r1", "Q?", None, database_url=url) == {"status": "disabled"}
        assert bridge.requests == []

        # A rejected descriptor never consumed the request; a valid one can still show it.
        install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.send(None, owner, "r1", "Q?", None, database_url=url) == {"status": "shown"}
        assert len(bridge.requests) == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM peer_stickers").fetchone()[0] == 1


def test_windows_bridge_passes_only_known_statuses_and_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    owner = NS(id=7, name="Alpha")
    db, url = mail_db(tmp_path)
    with FakeBridge([
        {"status": "app_offline"},
        {"status": "unconfirmed"},
        {"status": "not-a-status"},
        {"status": "shown", "extra": 1},
        (500, b"{}"),
    ]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        results = [stickers.send(None, owner, f"r{n}", "Q?", None, database_url=url)["status"] for n in range(5)]
        assert results == ["app_offline", "unconfirmed", "unconfirmed", "unconfirmed", "unconfirmed"]
    # App gone while the descriptor remains: connect refusal is app_offline, never shown.
    assert stickers.send(None, owner, "r9", "Q?", None, database_url=url) == {"status": "app_offline"}

    slow_path = tmp_path / "timeout.db"
    with sqlite3.connect(slow_path) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL)")
        conn.execute("INSERT OR REPLACE INTO mail_instances VALUES (1, 'inst-0002')")
    slow_url = f"sqlite:///{slow_path}"
    with FakeBridge([{"status": "shown"}], delay=0.4) as slow:
        (tmp_path / "home").joinpath("runtime", "sticker-bridge.json").write_text(
            json.dumps({"version": 1, "generation": "gen-1", "secret": "ab" * 32, "url": slow.url}),
            encoding="utf-8")
        (tmp_path / "home").joinpath("runtime", "sticker-bridge.json").chmod(0o600)
        monkeypatch.setattr(stickers, "BRIDGE_TIMEOUT", 0.1)
        assert stickers.send(None, owner, "slow", "Q?", None, database_url=slow_url) == {"status": "unconfirmed"}

    monkeypatch.setattr(stickers, "sys", NS(platform="freebsd"))
    assert stickers.send(None, owner, "other", "Q?", None, database_url=slow_url) == {"status": "unconfigured"}


def test_windows_bridge_connect_refused_returns_app_offline_and_keeps_receipt_free(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    owner = NS(id=7, name="Alpha")
    db, url = mail_db(tmp_path)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    stale_url = f"http://127.0.0.1:{port}/telemetry/sticker/display"
    install_bridge(tmp_path, monkeypatch, stale_url, generation="stale")

    assert stickers.send(None, owner, "r1", "Proceed?", None, database_url=url) == {"status": "app_offline"}
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM peer_stickers").fetchone()[0] == 0

    # When the app is back on the same endpoint, the same request id can still be shown once.
    with FakeBridge([{"status": "shown"}], port=port) as bridge:
        assert stickers.send(None, owner, "r1", "Proceed?", None, database_url=url) == {"status": "shown"}
        assert stickers.send(None, owner, "r1", "Proceed?", None, database_url=url) == {"status": "shown"}
        assert len(bridge.requests) == 1
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT request, status FROM peer_stickers").fetchall() == [("r1", "shown")]


def test_mac_bridge_signs_peer_only_and_preserves_local_finder(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    display = Mock(return_value="shown")
    monkeypatch.setattr(stickers, "_display", display)
    runtime = receiver(tmp_path / "mac.db")
    runtime.config.sticker_targets = ()
    runtime.config.sticker_target = None
    data = dict(kind=stickers.KIND, sender="Alpha", id=7, request="r1", question="Review?", detail=None,
                color="mint")
    draft = tmp_path / "draft.txt"
    draft.write_text("draft")
    with FakeBridge() as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url)
        assert stickers.receive(runtime, "linux", dict(data, file=str(draft)))[1] == {"status": "invalid"}
        assert stickers.receive(runtime, "linux", data)[1] == {"status": "shown"}
        display.assert_not_called()
        body = bridge.requests[0]["body"].copy()
        signature = body.pop("mac")
        desc = json.loads(path.read_text())
        expected = hmac.new(bytes.fromhex(desc["secret"]), canonical(body), hashlib.sha256).hexdigest()
        assert hmac.compare_digest(signature, expected)
        assert body["sender"] == dict(name="Alpha", id=data["id"], instance="", peer_label="linux")
        assert body["detail"] == "Color: mint." and "file" not in body
        assert stickers.send(runtime, NS(id=7, name="Alpha"), "r1", "Review?", None,
                             file=str(draft)) == {"status": "shown"}
        display.assert_called_once_with(dict(id="r1", text="Review?", detail=None, file=str(draft)), agent="Alpha")
        assert len(bridge.requests) == 1
        path.unlink()
        # Losing the descriptor after a confirmed POST must not redisplay on retry.
        assert stickers.receive(runtime, "linux", data)[1] == {"status": "shown"}
        assert display.call_count == 1
        assert stickers.receive(runtime, "linux", dict(data, request="r2"))[1] == {"status": "shown"}
        assert display.call_count == 2
        assert display.call_args.args[0]["forwardedFrom"] == "Alpha@linux"


def test_mac_bridge_never_falls_back_on_invalid_or_failed_delivery(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="darwin"))
    monkeypatch.setattr(stickers, "_present", Mock(side_effect=AssertionError))
    runtime = receiver(tmp_path / "mac.db")
    data = dict(kind=stickers.KIND, sender="Alpha", id=7, request="r1", question="Review?", detail=None)
    with FakeBridge([{"status": "app_offline"}, (500, b"{}")]) as bridge:
        path = install_bridge(tmp_path, monkeypatch, bridge.url, mode=0o644)
        assert stickers.receive(runtime, "linux", data)[1] == {"status": "disabled"}
        assert not bridge.requests
        path.chmod(0o600)
        for _ in range(2):
            assert stickers.receive(runtime, "linux", data)[1] == {"status": "app_offline"}
            assert stickers.receive(runtime, "linux", dict(data, request="r2"))[1] == {"status": "unconfirmed"}
        assert len(bridge.requests) == 2
    assert stickers.receive(runtime, "linux", dict(data, request="r3"))[1] == {"status": "app_offline"}


def test_windows_peer_bridge_signs_verified_origin_and_scopes_retries(tmp_path, monkeypatch):
    monkeypatch.setattr(stickers, "sys", NS(platform="linux"))
    db, url = mail_db(tmp_path)
    runtime = receiver(db)
    data = dict(kind=stickers.KIND, sender="Alpha", id=7, request="r1", question="確認?", detail=None)
    with FakeBridge([{"status": "shown"}, {"status": "invalid"}]) as bridge:
        install_bridge(tmp_path, monkeypatch, bridge.url)
        for label in ("", None, "bad label", "a" * 81):
            runtime.config.sticker_sources.add(label)
            assert stickers.receive(runtime, label, data)[1] == {"status": "invalid"}
        for field in ("peer_label", "event", "reference", "reply", "file"):
            assert stickers.receive(runtime, "linux", {**data, field: "lab.office"})[1] == {"status": "invalid"}
        assert not bridge.requests
        assert stickers.send(None, NS(name="Alpha", id=7), "r1", "確認?", None,
                             database_url=url) == {"status": "shown"}
        for _ in range(2):
            assert stickers.receive(runtime, "linux", data)[1] == {"status": "invalid"}
        assert len(bridge.requests) == 2
        local, remote = [row["body"] for row in bridge.requests]
        assert local["sender"] == dict(name="Alpha", id=7, instance="inst-0001")
        assert remote["sender"] == dict(name="Alpha", id=data["id"], instance="", peer_label="linux")
        assert remote.keys() == local.keys()
        assert remote["request"] != local["request"] and len(remote["request"]) <= 128
        mac = remote.pop("mac")
        secret = bytes.fromhex("ab" * 32)
        assert mac == hmac.new(secret, canonical(remote), hashlib.sha256).hexdigest()
        changed = dict(remote, sender=dict(remote["sender"], id=data["id"] + 1))
        assert mac != hmac.new(secret, canonical(changed), hashlib.sha256).hexdigest()
        remote["sender"]["peer_label"] = "lab.office"
        assert mac != hmac.new(secret, canonical(remote), hashlib.sha256).hexdigest()

        # A fresh receipt store forces another POST for the same authenticated request.
        other = receiver(tmp_path / "new.db")
        for label in ("linux", "lab.office"):
            assert stickers.receive(other, label, data)[1] == {"status": "invalid"}
        retry, different = [row["body"] for row in bridge.requests[2:]]
        assert retry["request"] == remote["request"] != different["request"]
        assert retry["nonce"] != remote["nonce"]

def test_unsent_routes_share_outbound_limit(tmp_path, monkeypatch):
    runtime = receiver(tmp_path / "routes.db")
    runtime.config.sticker_targets = ("@self",)
    probe = Mock(return_value={"status": "app_offline"})
    monkeypatch.setattr(stickers, "_screen", probe)
    args = (runtime, NS(id=1, name="Alpha"), "retry", "Proceed?", None)
    for _ in range(6):
        assert stickers.send(*args)["status"] == "app_offline"
    assert stickers.send(*args)["status"] == "rate_limited"
    assert stickers.send(runtime, args[1], "other", "Proceed?", None)["status"] == "rate_limited"
    assert probe.call_count == 6
    with sqlite3.connect(tmp_path / "routes.db") as conn:
        conn.execute("UPDATE sticker_route_retries SET created=0")
    probe.return_value = {"idle_seconds": None}
    display = Mock(return_value={"status": "shown"})
    monkeypatch.setattr(stickers, "_local", display)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: stickers.send(*args)["status"], range(2)))
    assert "shown" in results and set(results) <= {"shown", "unconfirmed"}
    display.assert_called_once()
