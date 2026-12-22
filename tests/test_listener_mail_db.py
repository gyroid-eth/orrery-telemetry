"""Tests for the shared `_listener_mail_db()` probe without implicit 8765 fallback."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from dashboard import graph_data, server


def _fake_lsof(monkeypatch, db_path: Path, calls: list[list[str]]) -> None:
    monkeypatch.setattr(graph_data.shutil, "which", lambda name: "/usr/sbin/lsof" if name == "lsof" else None)

    def run(cmd, **_kwargs):
        calls.append(list(cmd))
        if "-t" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="12345\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=f"n{db_path}\n", stderr="")

    monkeypatch.setattr(graph_data.subprocess, "run", run)


def test_server_and_graph_data_share_single_listener_mail_db():
    assert server._listener_mail_db is graph_data._listener_mail_db


@pytest.mark.parametrize("port", [8765, 18765])
def test_explicit_port_probes_that_port(monkeypatch, tmp_path: Path, port: int):
    db = tmp_path / "storage.sqlite3"
    db.write_bytes(b"")
    calls: list[list[str]] = []
    _fake_lsof(monkeypatch, db, calls)
    monkeypatch.setenv("AGENTSTACK_MCP_URL", f"http://127.0.0.1:{port}/mcp")

    assert graph_data._listener_mail_db() == os.path.realpath(db)
    assert server._listener_mail_db() == os.path.realpath(db)
    assert [cmd for cmd in calls if "-t" in cmd] == [
        ["/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
        ["/usr/sbin/lsof", "-nP", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"],
    ]


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/mcp",
    "https://127.0.0.1/mcp",
    "",
    "http://127.0.0.1:notaport/mcp",
])
def test_omitted_or_invalid_port_never_falls_back_to_8765(monkeypatch, url: str):
    monkeypatch.setenv("AGENTSTACK_MCP_URL", url)
    monkeypatch.setattr(
        graph_data.subprocess, "run",
        lambda *args, **kwargs: pytest.fail(f"must not probe listener for {url!r}: {args}"),
    )

    assert graph_data._listener_mail_db() == ""
    assert server._listener_mail_db() == ""
