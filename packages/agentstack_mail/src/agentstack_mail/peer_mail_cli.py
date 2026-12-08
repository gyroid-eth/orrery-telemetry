"""Minimal operator CLI for Peer Mail mTLS certificate generation."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from .peer_mail_https import generate_self_signed_ip_cert


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))


def _cmd_init_tls(args: argparse.Namespace) -> int:
    info = generate_self_signed_ip_cert(
        args.cert,
        args.key,
        bind_ip=args.bind_ip,
        days=args.days,
        common_name=args.common_name,
    )
    _print_json(
        {
            "cert_path": info["cert_path"],
            "key_path": info["key_path"],
            "bind_ip": info["bind_ip"],
            "cert_sha256": info["cert_sha256"],
        }
    )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentstack-peer-mail",
        description="Minimal operator CLI for Peer Mail mTLS setup.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_tls = sub.add_parser(
        "init-tls",
        help="Generate a self-signed ECDSA P-256 mTLS cert (serverAuth + clientAuth) and 0600 key",
    )
    p_tls.add_argument("--cert", required=True, help="Output certificate PEM path")
    p_tls.add_argument("--key", required=True, help="Output private key PEM path")
    p_tls.add_argument("--bind-ip", required=True, help="Explicit non-wildcard bind IPv4/IPv6 address")
    p_tls.add_argument("--days", type=int, default=90, help="Certificate validity days (default: 90)")
    p_tls.add_argument("--common-name", default=None, help="Optional X.509 Common Name")
    p_tls.set_defaults(func=_cmd_init_tls)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
