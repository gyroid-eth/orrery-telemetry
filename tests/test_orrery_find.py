"""orrery-find against made-up records of the five harnesses."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import sqlite3
import subprocess
import sys
import unicodedata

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
    write(home / ".codex/sessions/mixed.jsonl", [codex("境の語 前", when=at(30, 3600)), codex("境の語 後", when=at(30, -3600))])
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
    assert damaged.returncode == 3 and "NOT READ: 1 record: damaged lines" in damaged.stdout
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


def test_an_id_opens_through_a_link_and_after_compression(home):
    path = write(home / ".codex/sessions/a.jsonl", [codex("付箋の話")])
    child = home / "child.codex-home"
    child.mkdir()
    (child / "sessions").symlink_to(home / ".codex/sessions")
    seen = {hits(find(home, "付箋", CODEX_HOME=str(root), PYTHONHASHSEED=str(seed)))[0].split()[5]
            for root in (child, home / ".codex") for seed in range(4)}
    assert len(seen) == 1
    identity = seen.pop()
    assert all(find(home, "--open", identity, CODEX_HOME=str(child), PYTHONHASHSEED=str(seed)).returncode == 0 for seed in range(4))
    write(path.with_name("a.jsonl.zst"), [path.read_bytes()])
    path.unlink()
    assert find(home, "--open", identity).returncode == 0


def test_a_failure_is_not_the_same_as_nothing_found(home):
    path = home / ".codex/sessions/a.jsonl"
    row = json.dumps(codex("付箋 \ud83d 片割れ"), separators=(",", ":")).encode()
    write(path, [row + b"\n", re.sub(rb'"timestamp":"[^"]*"', b'"timestamp":99999999999999999999', row) + b"\n"])
    for encoding in ("utf-8", "ascii"):
        result = find(home, "付箋", PYTHONIOENCODING=encoding)
        assert result.returncode == 0 and len(hits(result)) == 1, result.stderr
    (home / ".agentstack/dashboard/codex_rollout.py").write_text("raise RuntimeError('付箋')")
    write(home / ".codex/sessions/b.jsonl.zst", [codex("x")])
    failed = find(home, "付箋")
    assert failed.returncode == 3 and "RuntimeError" in failed.stderr and "付箋" not in failed.stderr
    (home / ".agentstack/dashboard/codex_rollout.py").unlink()
    assert "codex_rollout.py is missing" in find(home, "無い語").stdout


@pytest.mark.parametrize("ascii_only", [True, False])
@pytest.mark.parametrize("said, word", [
    (unicodedata.normalize("NFD", "データベース"), "データベース"), ("データベース", unicodedata.normalize("NFD", "データベース")),
    ("ＯＲＲＥＲＹ", "orrery"), ("ﾃﾞｰﾀ", "データ"), ("2026", "２０２６"), ("sticker\n  count", "sticker count"), ("がぎぐ", "がぎぐ")])
def test_other_spellings_and_line_breaks_are_found(home, said, word, ascii_only):
    write(home / ".codex/sessions/a.jsonl", [json.dumps(codex(said), ensure_ascii=ascii_only, separators=(",", ":")).encode() + b"\n"])
    assert find(home, word).returncode == 0


def test_records_that_were_not_searched_are_reported(home):
    write(home / ".codex/sessions/sub/a.jsonl", [codex("付箋")])
    named = find(home, "付箋", "--agent", "SomeName")
    assert named.returncode == 3 and "NOT SHOWN: 1 more in records without an agent name" in named.stdout
    assert find(home, "無い語", "--agent", "SomeName").returncode == 1
    write(home / ".codex/sessions/cut.jsonl", [], days=5, tail='{"type":"response_item","payload":{"type":"message","x":"切れた語'.encode())
    assert find(home, "切れた語").returncode == 3
    if os.getuid():
        (home / ".codex/sessions/sub").chmod(0)
        blocked = find(home, "無い語")
        (home / ".codex/sessions/sub").chmod(0o700)
        assert blocked.returncode == 3 and "1 codex: not readable" in blocked.stdout


KEY = "Zq8Xw3Lm9Tr5Vb2Nc7Kd"


@pytest.mark.parametrize("text", [
    f"SECRET_KEY={KEY}", f"PRIVATE_KEY={KEY}", f"--token {KEY}", f"--password {KEY}", f"パスワードは {KEY}", f"パスワードは{KEY}です",
    f"the password is {KEY}", f'{{\\"token\\": \\"{KEY}\\"}}', f'password: "two words {KEY}"', f"curl -u me:{KEY} x",
    f"Authorization: Basic {KEY}==", f"tskey-auth-{KEY}", f"npm_{KEY}{KEY}", f"https://hooks.slack.com/services/T0/B0/{KEY}",
    f"xapp-1-{KEY}", f"123456789:AA{KEY}", f"ya29.{KEY}", f"AGE-SECRET-KEY-1{KEY}", f"鍵はsk-{KEY}です",
    f"sk-Zq8Xw3\x00{KEY}", f"sk-\x1b[1m{KEY}", f"{KEY}\n-----END RSA PRIVATE KEY-----", f"ｓｋ－{KEY}{KEY}"])
def test_common_key_shapes_are_hidden(home, text):
    write(home / ".codex/sessions/a.jsonl", [codex(f"目印。 {text} 終わり")])
    result = find(home, "目印")
    opened = find(home, "--open", hits(result)[0].split()[5])
    assert KEY not in result.stdout and "[hidden]" in result.stdout
    assert KEY not in opened.stdout or "ｓｋ" in text


def test_ordinary_text_is_not_hidden(home):
    text = ("目印。 token を 3 回読む commit 0fa2434c6f22015bf12382420436c8c8f558505b token usage was large"
            " 2f1c9a52-90a1-4c55-8c1e-1234567890ab トークンの話 password の欄 basic authentication")
    write(home / ".codex/sessions/a.jsonl", [codex(text)])
    opened = find(home, "--open", hits(find(home, "目印"))[0].split()[5])
    assert text in opened.stdout


def test_newer_repeat_is_kept_and_open_stays_in_the_hermes_session(home):
    write(home / ".codex/sessions/a.jsonl", [codex("はい 了解", when=at(seconds=9)), codex("はい 了解", when=at(seconds=1))])
    assert not hits(find(home, "了解"))[0].split()[5].endswith(":0")
    path, db = hermes(home)
    db.executemany("INSERT INTO messages(session_id, role, content, timestamp) VALUES(?,'user',?,?)", [
        ("A", "手前の発言", NOW.timestamp()), *[("B", f"別{n}", NOW.timestamp()) for n in range(5)], ("A", "探す発言", NOW.timestamp())])
    db.commit()
    db.close()
    opened = find(home, "--open", hits(find(home, "探す発言"))[0].split()[5]).stdout
    assert "手前の発言" in opened and "別4" not in opened


def continued(result):
    line = result.stdout.splitlines()[-1]
    assert "NOT FINISHED" in line and "older records left" in line
    return shlex.split(line.split("Continue: ")[1])[1:]


def test_a_stopped_search_says_so_and_continues_to_the_end(home):
    paths = [write(home / f".codex/sessions/{n}.jsonl", [codex(f"番号{n} 語", when=at(days=n))], days=n) for n in range(4)]
    result = find(home, "番号", "--seconds", "0")
    assert result.returncode == 0 and "1 hit so far" in result.stdout and "3 older records left" in result.stdout
    # An unread record that changes in the meantime is still searched.
    os.utime(paths[3])
    seen = [line.split()[-2] for line in hits(result)]
    for _ in range(9):
        if "NOT FINISHED" not in result.stdout:
            break
        result = find(home, *continued(result))
        seen += [line.split()[-2] for line in hits(result)]
    assert "NOT FINISHED" not in result.stdout and set(seen) == {"番号0", "番号1", "番号2", "番号3"}


def test_an_unfinished_search_is_not_the_same_as_nothing_found(home):
    for n in range(3):
        write(home / f".codex/sessions/{n}.jsonl", [codex("x")], days=n)
    result, codes = find(home, "無い語", "--seconds", "0"), []
    while "NOT FINISHED" in result.stdout:
        codes.append(result.returncode)
        assert "no hits so far" in result.stdout and "--since all" not in result.stdout.splitlines()[0]
        assert result.stdout.count("--continue") == 1
        result = find(home, *continued(result))
    assert codes == [3, 3] and result.returncode == 1 and "so far" not in result.stdout


def follow(home, *arguments):
    """Every part of a search that stops after each record."""
    parts = [find(home, "--seconds", "0", *arguments)]
    while "NOT FINISHED" in parts[-1].stdout:
        assert len(parts) < 20, "the search does not get any further"
        parts.append(find(home, *continued(parts[-1])))
    return parts


def test_records_changed_at_the_same_time_are_each_read_once(home):
    for n in range(5):
        path = write(home / f".codex/sessions/{n}.jsonl", [codex(f"番号{n} 語")])
        os.utime(path, (NOW.timestamp() - 9, NOW.timestamp() - 9))
    parts = follow(home, "番号")
    assert len(parts) == 5 and sorted(line.split()[-2] for part in parts for line in hits(part)) == [f"番号{n}" for n in range(5)]


def test_the_continuation_keeps_words_that_look_like_options(home):
    for n in range(3):
        write(home / f".codex/sessions/{n}.jsonl", [codex(f"番号{n} --limit '$x' 語")], days=n)
    parts = follow(home, "--", "--limit", "'$x' 語")
    assert len(parts) == 3 and all(len(hits(part)) == 1 for part in parts)


def test_the_last_part_remembers_what_an_earlier_part_could_not_read(home):
    write(home / ".codex/sessions/a.jsonl", [codex("x"), '{"message" 語}\n'.encode()])
    for n in (1, 2):
        write(home / f".codex/sessions/{n}.jsonl", [codex("x")], days=n)
    last = follow(home, "無い語")[-1]
    assert last.returncode == 1 and "no hits in the rest" in last.stdout
    for arguments in (["語"], ["付箋", "--agent", "SomeName"]):
        if "付箋" in arguments:
            write(home / ".codex/sessions/a.jsonl", [codex("付箋")])
        last = follow(home, *arguments)[-1]
        assert last.returncode == 3 and "in an earlier part of this search" in last.stdout


def test_hits_cut_by_the_limit_are_announced_as_lost(home):
    write(home / ".codex/sessions/a.jsonl", [codex(f"番号{n}", when=at(seconds=n)) for n in range(5)])
    write(home / ".codex/sessions/b.jsonl", [codex("x")], days=0.001)
    assert "Hits over --limit will not come back" in find(home, "番号", "--limit", "2", "--seconds", "0").stdout.splitlines()[-1]


def test_searches_take_turns_and_a_dead_one_does_not_block(home):
    write(home / ".codex/sessions/a.jsonl", [codex("付箋")])
    command = str(home / ".agentstack/bin/orrery-find")
    holder = subprocess.Popen([sys.executable, "-c", "import fcntl,os,sys,time;f=os.open(sys.argv[1],os.O_RDONLY);"
                               "fcntl.flock(f,fcntl.LOCK_EX);print(1,flush=True);time.sleep(60)", command], stdout=subprocess.PIPE)
    try:
        holder.stdout.readline()
        busy = find(home, "付箋", "--seconds", "0.3")
        assert busy.returncode == 3 and "NOT SEARCHED: another search" in busy.stdout
        waiting = subprocess.Popen([sys.executable, command, "付箋", "--seconds", "20"], stdout=subprocess.PIPE, text=True,
                                   env={"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"})
        with pytest.raises(subprocess.TimeoutExpired):
            waiting.wait(1)
    finally:
        holder.kill()
        holder.wait()
        holder.stdout.close()
    assert "1 hit;" in waiting.communicate(timeout=10)[0] and waiting.returncode == 0


def test_a_long_line_in_small_blocks_is_not_scanned_again_for_each_block():
    tool, scanned = runpy.run_path(str(ROOT / "bin/orrery-find")), []

    class Buffer(bytearray):
        def rfind(self, *arguments):
            scanned.append(len(self))
            return super().rfind(*arguments)

    blocks = [b"first\n", *[b"x" * 65536] * 960, b"\nlast"]  # one 60 MB line
    tool["chunks"].__globals__.update(bytearray=Buffer, archive=lambda: {"archive_blocks": lambda path: iter(blocks)})
    parts = list(tool["chunks"](Path("a.jsonl.zst")))
    size = sum(map(len, blocks))
    assert sum(scanned) <= 2 * size
    assert b"".join(part for _, part in parts) == b"".join(blocks)


def test_a_word_or_an_id_is_required():
    for arguments in ((), ("a", "--open", "c00000000:1"), ("a", "--since", "soon"), ("a", "--limit", "0"), ("a", "--seconds", "-1"),
                      ("a", "--continue", "x")):
        assert subprocess.run([sys.executable, ROOT / "bin/orrery-find", *arguments], capture_output=True).returncode == 2


def test_installer_ships_the_command_and_every_agent_is_told_once():
    installer = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")
    assert 'cp "$REPO_ROOT/bin/orrery-find" "$BIN_DIR/orrery-find"' in installer and '"$BIN_DIR/orrery-find" ' in installer
    assert os.access(ROOT / "bin/orrery-find", os.X_OK)
    for shared in ("claude/CLAUDE.md", "codex/AGENTS.md"):  # Antigravity, dsh and Hermes share the latter
        assert (ROOT / shared).read_text(encoding="utf-8").count("orrery-find") == 1
