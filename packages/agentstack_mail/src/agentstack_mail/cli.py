"""Console entry point for the isolated ORRERY Mail HTTP server."""

from __future__ import annotations

import argparse
import ipaddress
from collections.abc import Sequence
from typing import Any

from .config import _build_decouple_config, get_settings
from .path_alias import PathAliasMiddleware, expand_alias_paths
from .local_http import LocalPageMiddleware, add_managed_liveness_route


_GRACEFUL_SHUTDOWN_SECONDS = 8.0


def _normalized_path(raw_path: str) -> str:
    path = raw_path.strip()
    if not path:
        raise RuntimeError("ORRERY Mail HTTP path must not be empty")
    return path if path.startswith("/") else f"/{path}"


def _is_loopback_host(raw_host: str) -> bool:
    host = raw_host.strip().lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentstack-mail",
        description="Run the loopback-only ORRERY Mail MCP server.",
    )
    parser.add_argument("--host", metavar="HOST", help="loopback bind host")
    parser.add_argument("--port", metavar="PORT", type=int, help="HTTP listen port")
    parser.add_argument("--path", metavar="PATH", help="MCP HTTP path")
    parser.add_argument(
        "--global-config",
        metavar="FILE",
        help="explicit isolated global S1 preparation configuration",
    )
    parser.add_argument(
        "--peer-mail-config",
        metavar="FILE",
        help="opt-in isolated Peer-Mail v1 runtime configuration JSON",
    )
    return parser


def _build_mcp_server(*, peer_mail_service: Any = None) -> Any:
    # Keep the FastMCP/application import behind argument parsing so --help is
    # fast, warning-free, and unable to initialize runtime state.
    from .app import build_mcp_server

    if peer_mail_service is None:
        return build_mcp_server()
    return build_mcp_server(peer_mail_service=peer_mail_service)


def _resolve_peer_mail_config(cli_value: str | None) -> str | None:
    if cli_value is not None:
        return cli_value.strip() or None
    raw = _build_decouple_config()("AGENTSTACK_MAIL_PEER_CONFIG", default="")
    return str(raw).strip() or None


def main(argv: Sequence[str] | None = None) -> None:
    """Run the exact contract MCP boundary on its isolated HTTP endpoint."""
    args = _parser().parse_args(argv)
    peer_mail_config = _resolve_peer_mail_config(args.peer_mail_config)
    if args.global_config is not None and peer_mail_config is not None:
        raise RuntimeError("--global-config and --peer-mail-config cannot be combined")
    settings = get_settings()
    host = (
        args.host if args.host is not None else settings.http.host
    ).strip()
    port = args.port if args.port is not None else settings.http.port
    path = args.path if args.path is not None else settings.http.path
    if settings.agent_name_enforcement_mode != "passthrough":
        raise RuntimeError(
            "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough is required"
        )
    if not _is_loopback_host(host):
        raise RuntimeError(
            "the first ORRERY Mail HTTP entry point is loopback-only; "
            "use --host or set AGENTSTACK_MAIL_HTTP_HOST to 127.0.0.1, ::1, "
            "or localhost"
        )
    if settings.http.bearer_token or settings.http.jwt_enabled:
        raise RuntimeError(
            "HTTP bearer/JWT authentication is not wired into the first "
            "ORRERY Mail entry point; refusing to start with auth configured"
        )

    canonical_path = _normalized_path(path)
    from starlette.middleware import Middleware

    middleware = [Middleware(LocalPageMiddleware)]
    if expand_alias_paths(canonical_path, settings.http.path_aliases):
        middleware.append(
            Middleware(
                PathAliasMiddleware,
                canonical=canonical_path,
                aliases=tuple(settings.http.path_aliases),
            )
        )

    peer_stack = None
    if peer_mail_config is not None:
        from .peer_mail_cli import build_peer_mail_runtime_stack, load_peer_mail_config

        cfg = load_peer_mail_config(peer_mail_config)
        if cfg.get("enabled", True) is False:
            server = _build_mcp_server()
        else:
            peer_stack = build_peer_mail_runtime_stack(
                peer_mail_config,
                normal_database_url=settings.database.url,
                run_preflight=True,
            )
            peer_stack.start()
            try:
                server = _build_mcp_server(peer_mail_service=peer_stack.service)
            except Exception:
                peer_stack.stop()
                raise
    elif args.global_config is None:
        server = _build_mcp_server()
    else:
        from .global_server import build_global_server

        server = build_global_server(args.global_config)
    add_managed_liveness_route(server)
    try:
        server.run(
            transport="streamable-http",
            host=host,
            port=port,
            path=canonical_path,
            middleware=middleware,
            log_level=settings.log_level.lower(),
            json_response=True,
            stateless_http=True,
            # FastMCP 2.13 otherwise supplies zero seconds, which immediately
            # cancels lifespan cleanup and leaves SQLite WAL/SHM sidecars behind.
            # Keep this below the service supervisor's 10-second TERM grace.
            uvicorn_config={
                "loop": "asyncio",
                "ws": "none",
                "timeout_graceful_shutdown": _GRACEFUL_SHUTDOWN_SECONDS,
            },
        )
    finally:
        if peer_stack is not None:
            peer_stack.stop()


if __name__ == "__main__":
    main()
