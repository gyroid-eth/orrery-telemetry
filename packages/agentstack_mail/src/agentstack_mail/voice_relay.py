"""Two fixed voice WebSocket upgrades, shared by the dashboard and Peer Mail."""
import base64
from contextlib import suppress
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import threading

PROTOCOL = "orrery-voice-v1"
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PATHS = ("/voice/ws", "/voice/status")


def cockpit():
    # Reuse the existing cockpit address even if phone access is disabled.
    home = Path(os.environ.get("AGENTSTACK_HOME") or Path.home() / ".agentstack")
    path = Path(os.environ.get("AGENTSTACK_MOBILE_CONFIG") or home / "mobile.json").expanduser()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        raise ValueError
    port = data.get("cockpit_port", 8791)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError
    return http.client.HTTPConnection("127.0.0.1", port, timeout=5)


def _copy(source, dest):
    try:
        while chunk := source.read1(65536):
            dest.sendall(chunk)
    except OSError:
        pass
    finally:
        with suppress(OSError):
            dest.shutdown(socket.SHUT_RDWR)


def forward(handler, path, connect_peer=None):
    """Return a failure status before upgrading, or own both streams to EOF."""
    handler.close_connection = True
    headers = handler.headers
    key = headers.get("Sec-WebSocket-Key", "")
    if (path not in PATHS or handler.command != "GET" or "Origin" in headers
            or headers.get_all("X-Orrery-Voice") != ["1"]
            or headers.get_all("Sec-WebSocket-Protocol") != [PROTOCOL]
            or headers.get("Upgrade", "").lower() != "websocket"
            or headers.get("Connection", "").lower() != "upgrade"
            or headers.get("Sec-WebSocket-Version") != "13"
            or not re.fullmatch(r"[A-Za-z0-9+/]{21}[AQgw]==", key)):
        return 403
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
    outgoing = {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Key": key,
                "Sec-WebSocket-Version": "13", "Sec-WebSocket-Protocol": PROTOCOL, "X-Orrery-Voice": "1"}
    conn = None
    switched = False
    try:
        if connect_peer is None:
            conn = cockpit()
            outgoing["Origin"] = f"http://127.0.0.1:{conn.port}"
        else:
            conn = connect_peer()
            path = "/v1/relay" + path
        conn.request("GET", path, headers=outgoing)
        sock = conn.sock
        # Keep the same buffered reader for the first frame, which can arrive
        # in the same TLS record as the upgrade response.
        with sock.makefile("rb") as stream:
            status = stream.readline(4096).split()
            if len(status) < 2:
                return 503
            if status[1] != b"101":
                return 426 if status[1] in (b"404", b"405", b"426") else 503
            response = http.client.parse_headers(stream)
            if (response.get("Sec-WebSocket-Accept") != accept
                    or response.get("Sec-WebSocket-Protocol") != PROTOCOL
                    or response.get("Upgrade", "").lower() != "websocket"
                    or "Sec-WebSocket-Extensions" in response):
                return 426
            switched = True
            handler.protocol_version = "HTTP/1.1"
            handler.send_response(101)
            handler.send_header("Connection", "Upgrade")
            handler.send_header("Upgrade", "websocket")
            handler.send_header("Sec-WebSocket-Accept", accept)
            handler.send_header("Sec-WebSocket-Protocol", PROTOCOL)
            handler.end_headers()
            handler.close_connection = True
            handler.connection.settimeout(45)
            sock.settimeout(45)
            upload = threading.Thread(target=_copy, args=(handler.rfile, sock), daemon=True)
            upload.start()
            _copy(stream, handler.connection)
            upload.join()
    except (OSError, ValueError, http.client.HTTPException):
        if not switched:
            return 503
    finally:
        if conn is not None:
            conn.close()
    return None
