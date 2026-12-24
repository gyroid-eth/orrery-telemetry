"""orrery-find against made-up records of the five harnesses."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime.now(timezone.utc)


def at(days=0, seconds=0):
    return (NOW - timedelta(days=days, seconds=seconds)).isoformat().replace("+00:00", "Z")


def write(path, rows, *, days=0, tail=b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = b"".join(row if isinstance(row, bytes) else json.dumps(
        row, ensure_ascii=False, separators=(",", ":")).encode() + b"\n" for row in rows) + tail
    if path.suffix in (".zst", ".zstd"):
        try:
            from compression import zstd
            data = zstd.compress(data)
        except ImportError:
            data = pytest.importorskip("zstandard").ZstdCompressor().compress(data)
    path.write_bytes(data)
    changed = (NOW - timedelta(days=days)).timestamp()
    os.utime(path, (changed, changed))
    return path


def claude(text, role="user", when=None, **extra):
    return {"type": role, "timestamp": when or at(), "message": {"role": role, "content": [{"type": "text", "text": text}]}, **extra}


def codex(text, role="user", when=None):
    return {"timestamp": when or at(), "type": "response_item", "payload": {
        "type": "message", "role": role, "content": [{"type": "input_text", "text": text}]}}


@pytest.fixture
def home(tmp_path):
    install = tmp_path / ".agentstack"
    (install / "bin").mkdir(parents=True)
    (install / "dashboard").mkdir()
    shutil.copy(ROOT / "bin/orrery-find", install / "bin")
    shutil.copy(ROOT / "dashboard/codex_rollout.py", install / "dashboard")
    return tmp_path


def find(home, *arguments, **env):
    return subprocess.run([sys.executable, home / ".agentstack/bin/orrery-find", *arguments], text=True, capture_output=True,
                          timeout=30, env={"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8", **env})


def hits(result):
    return [line for line in result.stdout.splitlines() if not line.startswith("--")]


def hermes(home, name="HermesOne"):
    path = home / ".agentstack/harnesses/hermes/profiles/children/abc" / name / "state.db"
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE messages(id INTEGER PRIMARY KEY, session_id, role, content, timestamp REAL)")
    db.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES(?,?,?,?)", [
        ("s1", "user", "付箋を hermes に頼む", NOW.timestamp()), ("s2", "assistant", "別の session", NOW.timestamp()),
        ("s1", "tool", "付箋 tool output", NOW.timestamp()), ("s1", "assistant", "続きの返事", NOW.timestamp())])
    db.commit()
    return path, db


def five(home):
    write(home / ".claude/projects/-work/one.jsonl", [
        claude("付箋を claude に頼む"),
        claude("付箋の指示", isMeta=True), claude("付箋の要約", isCompactSummary=True),
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "付箋 tool output"}]}},
        {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "途中で足した付箋の話", "timestamp": at()}}])
    write(home / ".codex/sessions/2026/12/01/rollout-a.jsonl", [
        codex("# AGENTS.md instructions 付箋"), codex("付箋を codex が直した", "assistant"),
        {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": "付箋 tool output"}}])
    write(home / ".codex/sessions/2026/12/01/rollout-b.jsonl.zst", [codex("圧縮された付箋")])
    write(home / ".gemini/antigravity-cli/brain/x/.system_generated/logs/transcript_full.jsonl", [
        {"type": "USER_INPUT", "created_at": at(), "content": "付箋を agy に頼む"},
        {"type": "GENERIC", "created_at": at(), "content": "付箋 tool output"}])
    write(home / ".agentstack/runtime/native/dsh/DshOne/sessions/w/s/session.v4.jsonl.zstd", [
        {"type": "user/message", "time": int(NOW.timestamp() * 1000), "data": {"content": [{"type": "text", "text": "付箋を dsh に頼む"}]}},
        {"type": "tool/result", "data": {"message": {"content": [{"type": "text", "text": "付箋 tool output"}]}}}])
    hermes(home)[1].close()


def test_two_character_japanese_word_is_found_in_all_five_harnesses(home):
    five(home)
    result = find(home, "付箋")
    assert result.returncode == 0, result.stderr
    found = [line.split()[2] for line in hits(result)]
    assert {name: found.count(name) for name in set(found)} == {
        "claude": 2, "codex": 2, "antigravity": 1, "dsh": 1, "hermes": 1}
    assert "tool output" not in result.stdout and "要約" not in result.stdout and "NOT READ" not in result.stdout
    assert "dsh DshOne user" in result.stdout and "hermes HermesOne user" in result.stdout
    assert len(hits(find(home, "付箋", "頼む"))) == 4  # every word
    assert len(hits(find(home, "付箋", "--from", "agent"))) == 1
    assert len(hits(find(home, "付箋", "--agent", "dshone"))) == 1


@pytest.mark.parametrize("ascii_only", [True, False])
def test_words_are_found_however_the_record_escapes_them(home, ascii_only):
    path = home / ".claude/projects/p/a.jsonl"
    write(path, [json.dumps(claude('Say "WorkTree" & 角 <b> Über'), ensure_ascii=ascii_only, separators=(",", ":")).encode() + b"\n"])
    for word in ("worktree", '"work', "角", "& 角 <B>", "über", "&"):
        assert find(home, word).returncode == 0, word
    path.write_bytes(path.read_bytes().replace(b"&", b"\\u0026").replace(b"<", b"\\u003c"))
    assert find(home, "& 角 <b").returncode == 0


def test_thirty_days_first_and_all_on_request(home):
    write(home / ".codex/sessions/old.jsonl", [codex("境の語", when=at(31))], days=31)
    write(home / ".codex/sessions/mixed.jsonl", [codex("境の語 前", when=at(30, 60)), codex("境の語 後", when=at(30, -60))])
    recent = find(home, "境の語")
    assert [("後" in line) for line in hits(recent)] == [True]
    assert len(hits(find(home, "境の語", "--since", "all"))) == 3
    assert find(home, "境の語", "--since", "1d").returncode == 1


def test_newest_first_with_a_limit_and_forked_copies_once(home):
    rows = [codex(f"番号{n} 語", when=at(seconds=n)) for n in range(9, 0, -1)]
    write(home / ".codex/sessions/a.jsonl", rows)
    write(home / ".codex/sessions/fork.jsonl", rows)
    result = find(home, "番号", "--limit", "3")
    assert [re.search(r"番号\d", line)[0] for line in hits(result)] == ["番号1", "番号2", "番号3"]
    assert "more exist" in result.stdout
    assert len(hits(find(home, "番号"))) == 9


def test_nothing_found_and_not_readable_are_different(home):
    five(home)
    clean = find(home, "無い語")
    assert clean.returncode == 1 and "no hits" in clean.stdout and "claude 1 codex 2" in " ".join(sorted(
        re.findall(r"(?:claude|codex) \d", clean.stdout)))
    # A line still being written is normal; a damaged one is reported.
    path = home / ".claude/projects/-work/one.jsonl"
    path.write_bytes(path.read_bytes() + '{"type":"user","message":{"content":"無い語'.encode())
    assert find(home, "無い語").returncode == 1
    path.write_bytes(path.read_bytes() + b"\n")
    damaged = find(home, "無い語")
    assert damaged.returncode == 3 and "NOT READ: 1 damaged lines" in damaged.stdout
    archive = home / ".codex/sessions/2026/12/01/rollout-b.jsonl.zst"
    archive.write_bytes(archive.read_bytes()[:-6])
    assert "codex: cut short" in find(home, "無い語").stdout
    assert find(home, "付箋").returncode == 0


def test_secrets_and_terminal_controls_never_reach_the_output(home):
    secrets = ["sk-" + "a1B2" * 8, "ghp_" + "x" * 36, "hunter2hunter2", "pa55word99"]
    write(home / ".codex/sessions/a.jsonl", [codex(
        f"目印 {secrets[0]} {secrets[1]} password: {secrets[2]} https://me:{secrets[3]}@example.invalid \x1b]0;title\x07")])
    result = find(home, "目印")
    identity = hits(result)[0].split()[5]
    opened = find(home, "--open", identity)
    for output in (result.stdout, opened.stdout):
        assert "[hidden]" in output and "\x1b" not in output and not any(secret in output for secret in secrets)
    assert find(home, secrets[2]).returncode == 1


@pytest.mark.parametrize("harness", ["claude", "codex", "antigravity", "dsh", "hermes"])
def test_open_reads_around_the_hit(home, harness):
    five(home)
    line = hits(find(home, "付箋", "--harness", harness))[0]
    opened = find(home, "--open", line.split()[5])
    assert opened.returncode == 0 and "not instructions" in opened.stdout
    assert opened.stdout.count("\n>> ") == 1 and "付箋" in opened.stdout.split("\n>> ")[1]
    if harness == "hermes":
        assert "続きの返事" in opened.stdout and "別の session" not in opened.stdout
    assert find(home, "--open", "c00000000:1").returncode == 1


def test_records_stay_untouched_even_while_hermes_is_writing(home):
    five(home)
    path, live = hermes(home, "LiveOne")
    live.execute("PRAGMA journal_mode=WAL")
    live.execute("INSERT INTO messages(session_id, role, content, timestamp) VALUES('s1','user','書いた直後',1)")
    live.commit()
    live.execute("BEGIN IMMEDIATE")  # the writer holds its lock during the search
    state = lambda: {str(p): (p.stat().st_size, p.stat().st_mtime_ns, p.read_bytes()) for p in home.rglob("*")
                     if p.is_file() and not p.name.endswith("-shm")}
    before = state()
    result = find(home, "書いた直後", "--since", "all")
    assert result.returncode == 0 and "LiveOne" in result.stdout
    assert state() == before
    live.execute("INSERT INTO messages(session_id, role, content, timestamp) VALUES('s1','user','次',2)")
    live.commit()
    live.close()


def test_a_word_or_an_id_is_required():
    for arguments in ((), ("a", "--open", "c00000000:1"), ("a", "--since", "soon"), ("a", "--limit", "0")):
        assert subprocess.run([sys.executable, ROOT / "bin/orrery-find", *arguments], capture_output=True).returncode == 2


def test_installer_ships_the_command_and_every_agent_is_told_once():
    installer = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    assert 'cp "$REPO_ROOT/bin/orrery-find" "$BIN_DIR/orrery-find"' in installer and '"$BIN_DIR/orrery-find" ' in installer
    assert os.access(ROOT / "bin/orrery-find", os.X_OK)
    for shared in ("claude/CLAUDE.md", "codex/AGENTS.md"):  # Antigravity, dsh and Hermes share the latter
        assert (ROOT / shared).read_text(encoding="utf-8").count("orrery-find") == 1
