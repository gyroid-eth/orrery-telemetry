import json
import os
import stat
import time
from types import SimpleNamespace

import pytest

from dashboard import decode_sidecar as decode


SESSION = "test-session"
LAUNCH = "1" * 32
NEXT_LAUNCH = "2" * 32


@pytest.fixture
def path(tmp_path):
    path = tmp_path.resolve() / "generation"
    path.mkdir(mode=0o700)
    return path


def publish(path, at, **overrides):
    return decode.publish_request(path, **(dict(
        session_id=SESSION, launch_id=LAUNCH, request_id="first", tokens=40,
        seconds=2, at=at, estimated=False) | overrides))


def read(path, now, **overrides):
    return decode.read_decode_sidecar(path.parent, path.name, **(dict(
        session_id=SESSION, launch_id=LAUNCH, allowed_sources={"request"}, now=now) | overrides))


def test_atomic_private_replace_and_weighted_average(path):
    now = time.time()
    assert publish(path, now - 5)
    file = path / decode.FILENAME
    assert stat.S_IMODE(file.stat().st_mode) == 0o600
    with file.open("rb") as opened:
        assert publish(path, now - 1, request_id="second", tokens=90, seconds=3)
        assert json.load(opened)["tps"] == 20
    assert read(path, now) == dict(tps=30.0, avg_tps=26.0, at=now - 1,
                                  source="request", active=False, estimated=False)
    raw = json.loads(file.read_text())
    assert raw["session_id"] == SESSION and raw["request"] != "second"
    assert set(p.name for p in path.iterdir()) == {decode.FILENAME, ".decode.lock"}


def test_freshness_binding_source_and_clock_rollback(path):
    now = time.time()
    assert publish(path, now - 10)
    assert read(path, now - 10)
    assert read(path, now - 10.001) is None
    assert read(path, now + 290)
    assert read(path, now + 290.001) is None
    assert read(path, now, session_id="other") is None
    assert read(path, now, launch_id=NEXT_LAUNCH) is None
    assert read(path, now, allowed_sources={"stream", "engine"}) is None
    assert not publish(path, now - 11, request_id="wall-clock-rollback")
    assert not publish(path, now + 1, request_id="future")
    assert not publish(path, now - 9, launch_id=NEXT_LAUNCH)
    assert not publish(path, now - 9)
    assert read(path, now)["at"] == now - 10


def test_reused_directory_checks_generation_before_replacing(path):
    now = time.time()
    assert publish(path, now - 6)
    current = NEXT_LAUNCH

    def fence(launch):
        return lambda _: launch == current

    assert not publish(path, now - 4, request_id="late", fence=fence(LAUNCH))
    assert read(path, now, launch_id=NEXT_LAUNCH) is None
    assert publish(path, now - 4, launch_id=NEXT_LAUNCH, fence=fence(NEXT_LAUNCH), tokens=70)
    assert read(path, now, launch_id=NEXT_LAUNCH)["avg_tps"] == 35
    assert not publish(path, now - 2, request_id="late", fence=fence(LAUNCH))


@pytest.mark.parametrize("attack", ["ancestor_symlink", "final_symlink", "fifo", "wrong_owner", "mode", "size"])
def test_unsafe_files_rejected_on_read_and_write(tmp_path, path, monkeypatch, attack):
    now = time.time()
    assert publish(path, now - 5)
    file = path / decode.FILENAME
    if attack == "ancestor_symlink":
        alias = tmp_path.resolve() / "alias"
        alias.symlink_to(path.parent, target_is_directory=True)
        path = alias / path.name
    elif attack == "final_symlink":
        target = file.with_name("target")
        file.rename(target)
        file.symlink_to(target)
    elif attack == "fifo":
        file.unlink()
        os.mkfifo(file, 0o600)
    elif attack == "wrong_owner":
        owner = os.getuid()
        monkeypatch.setattr(decode.os, "getuid", lambda: owner + 1)
    elif attack == "mode":
        file.chmod(0o640)
    else:
        with file.open("ab") as stream:
            stream.write(b" " * decode.MAX_BYTES)
    assert read(path, now) is None
    assert not publish(path, now - 1, request_id="later")


def test_file_cap_accepts_exactly_4096_bytes(path):
    now = time.time()
    assert publish(path, now - 5)
    file = path / decode.FILENAME
    with file.open("ab") as stream:
        stream.write(b" " * (decode.MAX_BYTES - file.stat().st_size))
    assert read(path, now)


@pytest.mark.parametrize("mode", [0o770, 0o777])
def test_private_file_in_writable_directory_is_rejected(path, mode):
    now = time.time()
    assert publish(path, now - 5)
    path.chmod(mode)
    assert stat.S_IMODE((path / decode.FILENAME).stat().st_mode) == 0o600
    assert read(path, now) is None
    assert not publish(path, now - 1, request_id="later")


def test_private_file_in_directory_with_wrong_owner_is_rejected(path, monkeypatch):
    now = time.time()
    assert publish(path, now - 5)
    original_fstat = os.fstat

    def fstat(fd):
        info = original_fstat(fd)
        if stat.S_ISDIR(info.st_mode):
            return SimpleNamespace(st_mode=info.st_mode, st_uid=info.st_uid + 1)
        return info

    monkeypatch.setattr(decode.os, "fstat", fstat)
    assert read(path, now) is None
    assert not publish(path, now - 1, request_id="later")


@pytest.mark.parametrize("changes", [
    {"active": 0}, {"active": True}, {"source": "arbitrary"}, {"estimated": 1}, {"tps": float("nan")},
    {"avg_tps": float("inf")}, {"tps": 5000.1}, {"seconds": 0}, {"private_body": "..."},
])
def test_schema_rejects_nonfinite_invalid_and_extra_fields(path, changes):
    now = time.time()
    assert publish(path, now - 5)
    file = path / decode.FILENAME
    value = json.loads(file.read_text())
    file.write_text(json.dumps(value | changes))
    assert read(path, now) is None


def test_contended_update_is_optional(path):
    now = time.time()
    with decode.open_directory(path) as directory, decode.try_lock(directory, ".decode.lock"):
        assert not publish(path, now - 2)
        assert not (path / decode.FILENAME).exists()
    assert publish(path, now - 2)
