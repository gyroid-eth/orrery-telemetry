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
        help="Peer Mail mTLS runtime configuration JSON (overrides auto-discovery)",
    )
    return parser


def _build_mcp_server(*, peer_mail_runtime: Any = None) -> Any:
    # Keep the FastMCP/application import behind argument parsing so --help is
    # fast, warning-free, and unable to initialize runtime state.
    from .app import build_mcp_server

    if peer_mail_runtime is None:
        return build_mcp_server()
    return build_mcp_server(peer_mail_runtime=peer_mail_runtime)


_PEER_CONFIG_DISABLE_VALUES = frozenset({"0", "false", "off"})


def _resolve_peer_mail_config(
    cli_value: str | None,
    database_url: str | None = None,
) -> str | None:
    if cli_value is not None:
        return cli_value.strip() or None
    raw = str(_build_decouple_config()("AGENTSTACK_MAIL_PEER_CONFIG", default="")).strip()
    if raw:
        if raw.lower() in _PEER_CONFIG_DISABLE_VALUES:
            return None
        return raw
    if database_url:
        from .peer_mail import discover_default_peer_config

        discovered = discover_default_peer_config(database_url)
        if discovered is not None:
            return str(discovered)
    return None


def main(argv: Sequence[str] | None = None) -> None:
    """Run the exact contract MCP boundary on its isolated HTTP endpoint."""
    args = _parser().parse_args(argv)
    explicit_peer_config = _resolve_peer_mail_config(args.peer_mail_config, database_url=None)
    if args.global_config is not None and explicit_peer_config is not None:
        raise RuntimeError("--global-config and --peer-mail-config cannot be combined")
    settings = get_settings()
    database_obj = getattr(settings, "database", None)
    database_url = getattr(database_obj, "url", None) if database_obj is not None else None
    peer_mail_config = (
        None
        if args.global_config is not None
        else _resolve_peer_mail_config(args.peer_mail_config, database_url=database_url)
    )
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

    peer_runtime = None
    if peer_mail_config is not None:
        from .peer_mail import PeerMailRuntime, load_peer_mail_config

        cfg = load_peer_mail_config(peer_mail_config)
        if not cfg.enabled:
            server = _build_mcp_server()
        else:
            peer_runtime = PeerMailRuntime(cfg, database_url=database_url)
            peer_runtime.start()
            try:
                server = _build_mcp_server(peer_mail_runtime=peer_runtime)
            except Exception:
                peer_runtime.stop()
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
        if peer_runtime is not None:
            peer_runtime.stop()


if __name__ == "__main__":
    main()
