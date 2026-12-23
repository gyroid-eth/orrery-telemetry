"""Deterministic atomic-write tests for ags_store_registration_token."""
from __future__ import annotations

import os
from pathlib import Path
import stat
import subprocess

ROOT = Path(__file__).resolve().parents[1]
LIB = ROOT / "bin" / "lib" / "agentstack-register.sh"
BASH = "/bin/bash"


def _run(runtime_dir: Path, script_body: str, *, env_extra: dict[str, str] | None = None):
    env = {
        **os.environ,
        "AGENTSTACK_RUNTIME_DIR": str(runtime_dir),
        **(env_extra or {}),
    }
    return subprocess.run(
        [BASH, "-c", f'set -euo pipefail; source "{LIB}"; {script_body}'],
        env=env,
        capture_output=True,
        text=True,
    )


def test_store_registration_token_replaces_inode_with_0600_temp_in_same_dir(tmp_path):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    token_file = runtime_dir / "agent_token_SampleAgent"
    token_file.write_text("old-token", encoding="utf-8")
    token_file.chmod(0o644)
    old_inode = token_file.stat().st_ino

    log_file = tmp_path / "mktemp.log"
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    mktemp_stub = stubs / "mktemp"
    mktemp_stub.write_text(
        "#!/bin/bash\n"
        'out="$(/usr/bin/mktemp "$@")"\n'
        'mode="$("/usr/bin/stat" -c %a "$out" 2>/dev/null || /usr/bin/stat -f %Lp "$out")"\n'
        f'printf "%s\\t%s\\n" "$out" "$mode" >> "{log_file}"\n'
        'printf "%s\\n" "$out"\n',
        encoding="utf-8",
    )
    mktemp_stub.chmod(0o755)

    res = _run(
        runtime_dir,
        "ags_store_registration_token SampleAgent new-token",
        env_extra={"PATH": f"{stubs}:{os.environ['PATH']}"},
    )
    assert res.returncode == 0, res.stderr
    assert token_file.read_text(encoding="utf-8") == "new-token"
    new_stat = token_file.stat()
    assert new_stat.st_ino != old_inode
    assert stat.S_IMODE(new_stat.st_mode) == 0o600
    assert log_file.exists(), "mktemp was not called"
    entries = [line.split("\t") for line in log_file.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    tmp_created, tmp_mode = entries[0]
    assert Path(tmp_created).parent == runtime_dir
    assert tmp_mode == "600"
    assert sorted(p.name for p in runtime_dir.iterdir()) == ["agent_token_SampleAgent"]


def test_store_registration_token_cleans_up_temp_and_keeps_old_on_mv_failure(tmp_path):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    token_file = runtime_dir / "agent_token_SampleAgent"
    token_file.write_text("old-token", encoding="utf-8")
    token_file.chmod(0o600)

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    mv_stub = stubs / "mv"
    mv_stub.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8")
    mv_stub.chmod(0o755)

    res = _run(
        runtime_dir,
        "ags_store_registration_token SampleAgent new-token",
        env_extra={"PATH": f"{stubs}:{os.environ['PATH']}"},
    )
    assert res.returncode != 0
    assert token_file.read_text(encoding="utf-8") == "old-token"
    assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
    assert sorted(p.name for p in runtime_dir.iterdir()) == ["agent_token_SampleAgent"]
