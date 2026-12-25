"""Dashboard startup serves without an external cleanup process."""

from __future__ import annotations

import socket
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import dashboard.server as server

pytestmark = pytest.mark.usefixtures("isolated_provider_stall_runtime")


def test_dashboard_import_without_posix_file_locking():
    root = Path(server.__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, "-c", "import subprocess, sys; sys.modules['fcntl'] = None; import dashboard.server"],
        cwd=root, capture_output=True, text=True, timeout=15,
    )
    assert result.returncode == 0, result.stderr


def test_main_serves_dashboard_without_cleanup_process_or_reverse_dns(monkeypatch):
    """Exercise main's real HTTP bind and handler without a persistent server."""
    cleanup = Mock()
    monkeypatch.setattr(server, "subprocess", SimpleNamespace(run=cleanup))
    monkeypatch.setattr(server, "_start_supervisor_watchdog", lambda: None)
    # Its first pass reads the real runtime and runs tmux per child; a thread
    # left running from here called later tests' subprocess stubs.
    monkeypatch.setattr(server, "_start_child_resume_maintenance", lambda: None)
    # On WSL its first pass reads the process table through the stub above.
    monkeypatch.setattr(server, "_start_wsl_anchor", lambda: None)
    monkeypatch.setattr(server, "_continue_wsl_interop", lambda: None)
    monkeypatch.setattr(server, "_start_provider_stall_monitor", lambda: None)
    monkeypatch.setattr(server, "BIND_HOST", "127.0.0.1")
    monkeypatch.setattr(server, "PORT", 0)

    def blocked_reverse_lookup(*_args):
        pytest.fail("dashboard startup must not depend on reverse DNS")

    monkeypatch.setattr(socket, "getfqdn", blocked_reverse_lookup)

    class SingleRequestServer(server.DashboardHTTPServer):
        def serve_forever(self):
            self.timeout = 5
            worker = threading.Thread(target=self.handle_request, daemon=True)
            worker.start()
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{self.server_port}/", timeout=5
                ) as response:
                    assert response.status == 200
                    assert b"AGENTSTACK_SERVER_DEFAULTS" in response.read()
            finally:
                worker.join(timeout=6)
                self.server_close()
            assert not worker.is_alive()

    monkeypatch.setattr(server, "DashboardHTTPServer", SingleRequestServer)

    server.main()

    cleanup.assert_not_called()
