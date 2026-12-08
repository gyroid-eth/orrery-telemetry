"""Codex History resolves only a project-scoped, verified session index.

Codex rollout files do not contain an agent name. A timestamp/cwd scan can
therefore select another concurrently started agent even when it finds only
one candidate. The reader must treat the runtime-written session index as the
only authority, verify it against both ORRERY Mail and the rollout header, and
fail closed when any part is unavailable.
"""
from __future__ import annotations

import builtins
import json
import runpy
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import pytest

from dashboard import server


AGENT = "IndexedCodex"
AGENT_ID = 42
OTHER_AGENT_ID = 99
SESSION_ID = "01a0a3cb-fc0b-7890-8819-1f9d6b764073"
LAUNCH_ID = "launch-current"
RECEIPT_ID = "receipt-current"


def _write_rollout(path: Path, session_id: str = SESSION_ID) -> None:
    path.write_text(
        json.dumps(
            {
                "type": "session_meta",
                "payload": {"id": session_id, "cwd": str(path.parent)},
            }
        )
        + "\n",
        encoding="utf-8",
    )


def _index_record(project_key: str, transcript: Path, **overrides: object) -> dict:
    record = {
        "schema_version": 2,
        "binding_kind": "self",
        "provider": "codex",
        "program": "codex-cli",
        "agent_id": AGENT_ID,
        "agent_name": AGENT,
        "project_key": project_key,
        "registered_by": AGENT,
        "launch_id": LAUNCH_ID,
        "receipt_id": RECEIPT_ID,
        "session_id": SESSION_ID,
        "transcript_path": str(transcript),
    }
    record.update(overrides)
    return record


def _write_index(index_dir: Path, agent_id: int, record: dict) -> None:
    path = index_dir / f"{agent_id}.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    path.chmod(0o600)


@pytest.fixture()
def binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    project = str(tmp_path / "project-a")
    other_project = str(tmp_path / "project-b")
    Path(project).mkdir()
    Path(other_project).mkdir()

    db = tmp_path / "mail.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                program TEXT,
                last_active_ts TEXT,
                inception_ts TEXT
            );
            """
        )
        con.executemany(
            "INSERT INTO projects (id, human_key) VALUES (?, ?)",
            [(1, project), (2, other_project)],
        )
        con.executemany(
            "INSERT INTO agents "
            "(id, project_id, name, program, last_active_ts, inception_ts) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            [
                (AGENT_ID, 1, AGENT, "codex-cli", "2026-09-15 06:00:00", "2026-09-15 06:00:00"),
                # Deliberately newer: an unscoped name lookup chooses this row.
                (OTHER_AGENT_ID, 2, AGENT, "codex-cli", "2026-09-15 07:00:00", "2026-09-15 07:00:00"),
            ],
        )

    index_dir = tmp_path / "session_index"
    index_dir.mkdir()
    launch_dir = tmp_path / "codex_launches"
    launch_dir.mkdir()
    (launch_dir / f"{AGENT_ID}.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "binding_expected": True,
                "provider": "codex",
                "program": "codex-cli",
                "agent_id": AGENT_ID,
                "agent_name": AGENT,
                "project_key": project,
                "launch_id": LAUNCH_ID,
                "launch_kind": "startup",
                "history_mode": "enabled",
                "expected_at": time.time(),
                "claimed_session_id": SESSION_ID,
                "binding_conflicted": False,
                "receipt_id": RECEIPT_ID,
                "last_reason": None,
            }
        ),
        encoding="utf-8",
    )
    transcript = tmp_path / "rollout-exact.jsonl"
    other_transcript = tmp_path / "rollout-other-project.jsonl"
    wrong_transcript = tmp_path / "rollout-stale-cache.jsonl"
    for path in (transcript, other_transcript, wrong_transcript):
        _write_rollout(path)

    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "PROJECT_KEY", project)
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(index_dir))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(launch_dir))
    server._TPATH_CACHE.clear()
    server._TPATH_OWNER.clear()
    yield {
        "db": db,
        "project": project,
        "other_project": other_project,
        "index_dir": index_dir,
        "launch_dir": launch_dir,
        "transcript": transcript,
        "other_transcript": other_transcript,
        "wrong_transcript": wrong_transcript,
    }
    server._TPATH_CACHE.clear()
    server._TPATH_OWNER.clear()


def _forbid_guesses(monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("Codex resolver entered a heuristic/provider fallback")

    # These are the old exact-but-unscoped helper and timestamp scan. Keeping
    # them as sentinels proves the resolver did not merely guess the right file.
    monkeypatch.setattr(server, "_indexed_transcript", forbidden)
    monkeypatch.setattr(server.os, "walk", forbidden)
    monkeypatch.setattr(server, "_agent_window", forbidden)


def test_valid_index_is_the_only_cold_resolution(binding, monkeypatch) -> None:
    _write_index(
        binding["index_dir"],
        AGENT_ID,
        _index_record(binding["project"], binding["transcript"]),
    )
    _forbid_guesses(monkeypatch)

    assert server._codex_transcript_path(AGENT) == str(binding["transcript"])


@pytest.mark.parametrize("cache_files", [False, True])
def test_plain_rollout_metadata_uses_the_session_start_byte_limit(binding, cache_files):
    path = binding["transcript"]
    _write_index(binding["index_dir"], AGENT_ID, _index_record(binding["project"], path))
    header = json.loads(path.read_text())
    header["padding"] = "x" * (128 * 1024)
    path.write_text(json.dumps(header) + "\n")
    assert server._codex_history_binding(AGENT, cache_files=cache_files)["transcript_path"] == str(path)

    header["padding"] = "é" * (128 * 1024)
    path.write_text(json.dumps(header, ensure_ascii=False) + "\n", encoding="utf-8")
    result = server._codex_history_binding(
        AGENT, cache_files=cache_files, now=time.time() + server.CODEX_BINDING_GRACE_SECONDS + 1)
    assert result["history_binding"] == "unconfirmed"
    assert "transcript_path" not in result


def _compress(data: bytes) -> bytes:
    try:
        from compression import zstd
    except ImportError:
        try:
            import zstandard
        except ImportError:
            executable = shutil.which("zstd")
            if executable is None:
                pytest.skip("A Zstandard compressor is required for this fixture")
            return subprocess.run([executable, "-c"], input=data, capture_output=True, check=True).stdout
        return zstandard.ZstdCompressor(write_checksum=True).compress(data)
    options = {zstd.CompressionParameter.checksum_flag: 1}
    return zstd.compress(data, options=options)


def _write_archive(binding, *, recorded=None):
    plain = binding["transcript"]
    archive = plain.with_suffix(".jsonl.zst")
    lines = [plain.read_bytes()]
    for text in ("earlier event", "latest event"):
        lines.append(json.dumps(dict(type="response_item", payload=dict(
            type="message", role="user", content=text))).encode() + b"\n")
    # Multiple frames, with a JSONL line spanning two frames.
    archive.write_bytes(_compress(lines[0] + lines[1][:12]) + _compress(lines[1][12:] + lines[2]))
    _write_index(binding["index_dir"], AGENT_ID, _index_record(
        binding["project"], recorded or plain, launch_origin="standalone"))
    return archive


@pytest.mark.parametrize("recorded_compressed", [False, True])
@pytest.mark.parametrize("decoder", ["auto", "package", "command"])
def test_exact_archive_is_read_when_plain_rollout_is_absent(binding, monkeypatch, recorded_compressed, decoder):
    plain = binding["transcript"]
    archive = _write_archive(binding, recorded=plain.with_suffix(".jsonl.zst") if recorded_compressed else plain)
    if decoder == "package":
        pytest.importorskip("zstandard")
    if decoder == "command" and shutil.which("zstd") is None:
        pytest.skip("The optional zstd command is unavailable")
    blocked_imports = {"compression"} if decoder == "package" else {"compression", "zstandard"}
    if decoder != "auto":
        _block_decoder_imports(monkeypatch, blocked_imports)
    _forbid_guesses(monkeypatch)
    # Prefer one plain transcript regardless of the receipt's representation.
    assert server._codex_transcript_path(AGENT) == str(plain)
    assert server.history_payload(AGENT, 1)["events"] == []
    plain.unlink()
    assert server._codex_transcript_path(AGENT) == str(archive)
    tail = server.history_payload(AGENT, 1)
    assert tail["ok"] and tail["source"] == "codex" and tail["has_more"]
    assert [e["text"] for e in tail["events"]] == ["latest event"]
    assert [e["text"] for e in server.history_payload(AGENT, 0)["events"]] == ["earlier event", "latest event"]
    archive.write_bytes(archive.read_bytes()[:-1])
    assert server.history_payload(AGENT, 1)["history_binding_reason_code"] == "compressed_history_invalid"


def _block_decoder_imports(monkeypatch, modules):
    real_import = builtins.__import__

    def unavailable(name, *args, **kwargs):
        if name in modules:
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", unavailable)


def test_compressed_rollout_passes_dashboard_and_bootstrap_resume_checks(binding, monkeypatch, tmp_path):
    plain = binding["transcript"]
    archive = _write_archive(binding)
    plain.unlink()
    bootstrap = tmp_path / "bin" / "agentstack-codex-bootstrap"
    bootstrap.parent.mkdir()
    bootstrap.touch()
    token = tmp_path / f"agent_token_{AGENT}"
    token.touch(mode=0o600)
    token.write_text("fixture-credential", encoding="utf-8")
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path))
    which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda name: "/fixture/codex" if name == "codex" else which(name))
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    assert server._resume_capability(AGENT, "codex-cli", category="gone", open_terminal=False) == "ready"
    launch = runpy.run_path(str(Path(__file__).resolve().parents[1] / "hooks" / "prepare-codex-session-binding.py"))
    registration = server._codex_registration(AGENT)
    assert launch["check_resume"](tmp_path, registration, resume_session_id=SESSION_ID,
                                  launch_origin="standalone") == (LAUNCH_ID, RECEIPT_ID, "codex-cli")
    launch["prepare"](tmp_path, registration, launch_kind="resume", history_mode="enabled",
                      resume_session_id=SESSION_ID, launch_origin="standalone")
    assert server._codex_transcript_path(AGENT) == str(archive)


def test_legacy_child_home_receipt_resolves_its_exact_shared_archive(binding, monkeypatch, tmp_path):
    suffix = Path("2026/09/18") / binding["transcript"].name
    old = tmp_path / "child-agents" / f"{AGENT}.codex-home" / "sessions" / suffix
    archive = _write_archive(binding, recorded=old)
    source = tmp_path / "source-home"
    location = (source / "sessions" / suffix).with_suffix(".jsonl.zst")
    location.parent.mkdir(parents=True)
    archive.rename(location)
    monkeypatch.setenv("CODEX_HOME", str(source))
    _forbid_guesses(monkeypatch)

    assert server._codex_transcript_path(AGENT) == str(location)
    provenance, error = server._codex_resume_provenance(AGENT)
    assert error is None and provenance["launch_origin"] == "standalone"


@pytest.mark.parametrize("damage", ["truncated", "invalid", "no_decoder"])
def test_archive_failures_report_reason_to_history_and_resume(binding, monkeypatch, damage):
    plain = binding["transcript"]
    archive = _write_archive(binding)
    plain.unlink()
    code = "compressed_history_invalid"
    if damage == "truncated":
        assert server._codex_transcript_path(AGENT) == str(archive)
        archive.write_bytes(archive.read_bytes()[:-1])
    elif damage == "invalid":
        archive.write_bytes(b"invalid archive")
    else:
        _block_decoder_imports(monkeypatch, {"compression", "zstandard"})
        monkeypatch.setattr(shutil, "which", lambda _name: None)
        code = "zstd_unavailable"
    assert server._codex_transcript_path(AGENT) is None
    assert server.history_payload(AGENT, 1)["history_binding_reason_code"] == code
    assert server._resume_capability(AGENT, "codex-cli", category="gone", open_terminal=False) == code


def test_archive_rollout_requires_the_exact_location_and_header(binding, monkeypatch, tmp_path):
    plain = binding["transcript"]
    archive = _write_archive(binding)
    # A present plain rollout with a mismatched header does not authenticate
    # its archive sibling. Neither does an archive found in another directory.
    _write_rollout(plain, session_id="different-session")
    _forbid_guesses(monkeypatch)
    assert server._codex_transcript_path(AGENT) is None
    plain.unlink()
    elsewhere = tmp_path / "unrelated"
    elsewhere.mkdir()
    moved = archive.rename(elsewhere / archive.name)
    assert server._codex_transcript_path(AGENT) is None
    archive.symlink_to(moved)
    assert server._codex_transcript_path(AGENT) is None
    archive.unlink()
    archive.write_bytes(_compress(json.dumps(dict(type="session_meta", payload=dict(id="different-session"))).encode()))
    assert server._codex_transcript_path(AGENT) is None


@pytest.mark.parametrize("cached", ["wrong_path", "none"])
def test_warm_wrong_or_none_cache_cannot_hide_a_valid_index(
    binding, monkeypatch, cached: str
) -> None:
    _write_index(
        binding["index_dir"],
        AGENT_ID,
        _index_record(binding["project"], binding["transcript"]),
    )
    now = time.time()
    cached_path = str(binding["wrong_transcript"]) if cached == "wrong_path" else None
    server._TPATH_CACHE[("codex", AGENT)] = (now, cached_path)
    _forbid_guesses(monkeypatch)

    assert server._codex_transcript_path(AGENT) == str(binding["transcript"])


def test_missing_index_ignores_a_stale_success_cache(binding, monkeypatch) -> None:
    server._TPATH_CACHE[("codex", AGENT)] = (
        time.time(),
        str(binding["wrong_transcript"]),
    )
    _forbid_guesses(monkeypatch)

    assert server._codex_transcript_path(AGENT) is None


def test_index_update_and_deletion_are_visible_without_cache_expiry(binding) -> None:
    first = binding["transcript"]
    second = binding["index_dir"].parent / "rollout-resumed.jsonl"
    _write_rollout(second)
    index_path = binding["index_dir"] / f"{AGENT_ID}.json"

    _write_index(
        binding["index_dir"], AGENT_ID, _index_record(binding["project"], first)
    )
    assert server._codex_transcript_path(AGENT) == str(first)

    _write_index(
        binding["index_dir"], AGENT_ID, _index_record(binding["project"], second)
    )
    assert server._codex_transcript_path(AGENT) == str(second)

    index_path.unlink()
    assert server._codex_transcript_path(AGENT) is None


@pytest.mark.parametrize(
    "defect",
    [
        "missing",
        "corrupt",
        "project",
        "agent_id",
        "provider",
        "provider_missing",
        "program",
        "header",
        "registered_by_parent",
        "registered_by_empty",
    ],
)
def test_invalid_or_missing_index_never_falls_back(
    binding, monkeypatch, defect: str
) -> None:
    index_path = binding["index_dir"] / f"{AGENT_ID}.json"
    transcript = binding["transcript"]
    record = _index_record(binding["project"], transcript)
    if defect == "corrupt":
        index_path.write_text("{", encoding="utf-8")
    elif defect != "missing":
        if defect == "project":
            record["project_key"] = binding["other_project"]
        elif defect == "agent_id":
            record["agent_id"] = OTHER_AGENT_ID
        elif defect == "provider":
            record["provider"] = "claude"
        elif defect == "provider_missing":
            record.pop("provider")
        elif defect == "program":
            with sqlite3.connect(binding["db"]) as con:
                con.execute(
                    "UPDATE agents SET program='claude-code' WHERE id=?",
                    (AGENT_ID,),
                )
        elif defect == "header":
            _write_rollout(transcript, "different-runtime-session")
        elif defect == "registered_by_parent":
            record["registered_by"] = "ParentAgent"
        elif defect == "registered_by_empty":
            record["registered_by"] = ""
        _write_index(binding["index_dir"], AGENT_ID, record)

    _forbid_guesses(monkeypatch)
    assert server._codex_transcript_path(AGENT) is None


def test_same_name_in_newer_other_project_cannot_take_the_binding(binding) -> None:
    _write_index(
        binding["index_dir"],
        AGENT_ID,
        _index_record(binding["project"], binding["transcript"]),
    )
    _write_index(
        binding["index_dir"],
        OTHER_AGENT_ID,
        _index_record(
            binding["other_project"],
            binding["other_transcript"],
            agent_id=OTHER_AGENT_ID,
        ),
    )

    assert server._codex_transcript_path(AGENT) == str(binding["transcript"])


def test_symlinked_sessions_path_is_verified_by_its_real_file(binding, tmp_path) -> None:
    sessions_link = tmp_path / "child-codex-home-sessions"
    sessions_link.symlink_to(binding["transcript"].parent, target_is_directory=True)
    linked_transcript = sessions_link / binding["transcript"].name
    _write_index(
        binding["index_dir"],
        AGENT_ID,
        _index_record(binding["project"], linked_transcript),
    )

    assert server._codex_transcript_path(AGENT) == str(linked_transcript)


@pytest.mark.parametrize(
    "header",
    [
        [],
        {"type": "session_meta", "payload": "invalid"},
    ],
    ids=["top-level-list", "payload-string"],
)
def test_structurally_invalid_rollout_header_is_unconfirmed(
    binding, monkeypatch, header: object
) -> None:
    binding["transcript"].write_text(json.dumps(header) + "\n", encoding="utf-8")
    _write_index(
        binding["index_dir"],
        AGENT_ID,
        _index_record(binding["project"], binding["transcript"]),
    )
    _forbid_guesses(monkeypatch)

    assert server._codex_transcript_path(AGENT) is None


def _make_provider_unknown(binding) -> None:
    with sqlite3.connect(binding["db"]) as con:
        con.execute("UPDATE agents SET program=NULL WHERE id=?", (AGENT_ID,))


def test_unknown_provider_history_does_not_enter_any_transcript_resolver(
    binding, monkeypatch
) -> None:
    _make_provider_unknown(binding)

    def forbidden(_name: str) -> None:
        raise AssertionError("unknown provider entered a transcript resolver")

    monkeypatch.setattr(server, "_transcript_path", forbidden)
    monkeypatch.setattr(server, "_codex_transcript_path", forbidden)
    result = server.history_payload(AGENT, 20)

    assert result["ok"] is False
    assert "provider" in result["error"].lower()
    assert "unconfirmed" in result["error"].lower()


def test_unknown_provider_resume_does_not_enter_any_transcript_resolver(
    binding, monkeypatch
) -> None:
    _make_provider_unknown(binding)

    def forbidden(_name: str) -> None:
        raise AssertionError("unknown provider entered a transcript resolver")

    monkeypatch.setattr(server, "_transcript_path", forbidden)
    monkeypatch.setattr(server, "_codex_transcript_path", forbidden)
    result = server.do_resume(AGENT)

    assert result["ok"] is False
    assert "provider" in result["error"].lower()
    assert "unconfirmed" in result["error"].lower()


def test_known_claude_resume_still_uses_the_legacy_resolver(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(server, "_agent_program", lambda _name: "claude-code")

    def claude_lookup(name: str) -> None:
        calls.append(name)
        return None

    monkeypatch.setattr(server, "_transcript_path", claude_lookup)
    result = server.do_resume("ClaudeAgent")

    assert calls == ["ClaudeAgent"]
    assert result["ok"] is False


def test_codex_history_never_falls_back_to_claude(monkeypatch) -> None:
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_codex_transcript_path", lambda _name: None)

    def forbidden(_name: str) -> None:
        raise AssertionError("Codex History searched a Claude transcript")

    monkeypatch.setattr(server, "_transcript_path", forbidden)
    result = server.history_payload(AGENT, 20)

    assert result["ok"] is False
    assert "unconfirmed" in result["error"].lower()


def test_existing_claude_history_path_is_unchanged(tmp_path, monkeypatch) -> None:
    transcript = tmp_path / "claude.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": "still Claude"}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(server, "_agent_program", lambda _name: "claude-code")
    monkeypatch.setattr(server, "_transcript_path", lambda _name: str(transcript))

    def forbidden(_name: str) -> None:
        raise AssertionError("a valid Claude path must not consult Codex")

    monkeypatch.setattr(server, "_codex_transcript_path", forbidden)
    result = server.history_payload("ClaudeAgent", 20)

    assert result["ok"] is True
    assert result["source"] == "claude"
    assert result["events"][0]["text"] == "still Claude"
