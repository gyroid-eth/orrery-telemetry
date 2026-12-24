"""Verify DashboardHTTPServer and ReaderServer log client disconnects in one line."""

from __future__ import annotations

import contextlib
import io
import os
import socket
import struct
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler

import pytest

from dashboard import mobile_relay, server as dashboard_server


@pytest.mark.parametrize(
    "server_cls",
    [dashboard_server.DashboardHTTPServer, mobile_relay.ReaderServer],
    ids=["dashboard", "relay"],
)
def test_client_disconnect_logs_one_line_and_keeps_real_tracebacks(server_cls) -> None:
    done = threading.Event()

    class ObservedServer(server_cls):
        def handle_error(self, request, client_address):
            try:
                super().handle_error(request, client_address)
            finally:
                done.set()

    class TestHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/ok":
                body = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/big":
                body = b"x" * (4 * 1024 * 1024)
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == "/other-pipe":
                r_fd, w_fd = os.pipe()
                os.close(r_fd)
                try:
                    os.write(w_fd, b"x")
                finally:
                    os.close(w_fd)
            elif self.path == "/other-sock":
                a, b = socket.socketpair()
                b.close()
                try:
                    a.sendall(b"x" * (1024 * 1024))
                finally:
                    a.close()
            elif self.path == "/boom":
                raise RuntimeError("real handler failure")

    def _run_case(action):
        done.clear()
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            action()
            assert done.wait(timeout=5.0), "handle_error was not called"
        return buf.getvalue()

    srv = ObservedServer(("127.0.0.1", 0), TestHandler)
    port = srv.server_address[1]
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        # 1. Normal response stays unchanged.
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/ok", timeout=5) as resp:
            assert resp.status == 200
            assert resp.read() == b'{"ok":true}'

        # 2. Client resets while server writes a large response.
        def write_rst():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
                sock.sendall(b"GET /big HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")

        out_write = _run_case(write_rst)
        assert "Traceback" not in out_write
        assert len(out_write.splitlines()) == 1
        assert "client disconnected:" in out_write
        assert "ObservedServer" in out_write
        assert "/big" not in out_write

        # 3. Unrelated BrokenPipeError from an internal pipe keeps full traceback.
        def other_pipe():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"GET /other-pipe HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                sock.recv(1024)

        out_pipe = _run_case(other_pipe)
        assert "Traceback" in out_pipe
        assert "BrokenPipeError" in out_pipe

        # 4. Unrelated BrokenPipeError/ConnectionResetError from another socket keeps full traceback.
        def other_sock():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"GET /other-sock HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                sock.recv(1024)

        out_sock = _run_case(other_sock)
        assert "Traceback" in out_sock
        assert ("BrokenPipeError" in out_sock) or ("ConnectionResetError" in out_sock)

        # 5. Regular handler exception keeps full traceback.
        def boom():
            with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
                sock.sendall(b"GET /boom HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                sock.recv(1024)

        out_boom = _run_case(boom)
        assert "Traceback" in out_boom
        assert "RuntimeError: real handler failure" in out_boom
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
