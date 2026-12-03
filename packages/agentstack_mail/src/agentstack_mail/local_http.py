"""Browser provenance admission before MCP routing, aliases and tool calls."""
from __future__ import annotations

import logging
import os
from typing import Any


LIVENESS_PATH = "/health/liveness"
LIVENESS_ENV = "AGENTSTACK_MAIL_MANAGED_LIVENESS"
LIVENESS_PID_HEADER = "X-Orrery-Mail-Pid"


def add_managed_liveness_route(server: Any) -> None:
    if os.environ.get(LIVENESS_ENV) != "1":
        return

    from starlette.requests import Request
    from starlette.responses import Response

    @server.custom_route(LIVENESS_PATH, methods=["GET"], include_in_schema=False)
    async def liveness(_request: Request) -> Response:
        # Prove that this event loop is responding without touching Mail state.
        return Response(status_code=204, headers={LIVENESS_PID_HEADER: str(os.getpid())})

    def log_access(record: logging.LogRecord) -> bool:
        args = record.args
        return not (isinstance(args, tuple) and len(args) == 5
                    and args[1:3] == ("GET", LIVENESS_PATH) and args[4] == 204)

    logging.getLogger("uvicorn.access").addFilter(log_access)


def request_from_own_page(scope: dict[str, Any]) -> bool:
    server = scope.get("server")
    if not server or not isinstance(server[1], int):
        return False
    port = server[1]
    allowed = {f"{host}:{port}" for host in ("127.0.0.1", "localhost", "[::1]")}
    headers: dict[bytes, list[str]] = {}
    for name, value in scope.get("headers", []):
        headers.setdefault(name.lower(), []).append(value.decode("latin-1").lower())
    if len(headers.get(b"host", [])) != 1 or headers[b"host"][0] not in allowed:
        return False
    for name in (b"origin", b"sec-fetch-site", b"sec-fetch-mode"):
        if len(headers.get(name, [])) > 1:
            return False
    origins = headers.get(b"origin", [])
    # No Origin is the established CLI/hook transport. An empty or null
    # browser Origin is not a local process and must fail closed.
    if origins and origins != ["http://" + headers[b"host"][0]]:
        return False
    return (headers.get(b"sec-fetch-site") != ["cross-site"]
            or headers.get(b"sec-fetch-mode") == ["navigate"])


class LocalPageMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") in {"http", "websocket"} and not request_from_own_page(scope):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                body = b'{"error":"request_denied"}'
                await send({"type": "http.response.start", "status": 403,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)
