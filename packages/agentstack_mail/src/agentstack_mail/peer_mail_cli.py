"""Operator CLI for Peer Mail: connect computers (pair/join/status) and make certificates (init-tls)."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from typing import Any

from .peer_mail_https import generate_self_signed_ip_cert

# Exit status for "saved, but the other computer does not answer yet".
EXIT_NOT_REACHABLE = 3
_ACCESS_NAMES = {"mail": "Mail only", "full": "Full access"}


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


def _say(args: argparse.Namespace, text: str = "") -> None:
    if not args.json:
        print(text, flush=True)


def _cmd_pair(args: argparse.Namespace) -> int:
    from .peer_mail_pair import pair

    result = pair(
        config=args.config,
        label=args.label,
        ip=args.ip,
        port=args.port,
        days=args.days,
        renew=args.renew,
        restart=not args.no_restart,
    )
    if args.json:
        _print_json(result)
        return 0
    if result["new_certificate"]:
        _say(args, f"Made a new certificate ({result['new_certificate']}).")
    if result["restarted"]:
        _say(args, "Restarted ORRERY Mail with the new settings.")
    if result["restart_needed"]:
        _say(args, "Restart ORRERY Mail to use it: agentstack-mailctl restart")
    _say(args, f"This computer:  {result['label']}  ({result['url']})")
    _say(args, f"Fingerprint:    {result['fingerprint_short']}")
    _say(args, f"Valid until:    {result['expires']} ({result['days_left']} days)")
    _say(args)
    if result["rejoin_needed"]:
        names = ", ".join(result["rejoin_needed"])
        _say(args, f"The certificate or address changed. On {names}, join this code again.")
    _say(args, "Send this code to the other computer (it holds no secret):")
    _say(args)
    _say(args, result["code"])
    _say(args)
    _say(args, "On the other computer, run this and paste the code when it asks:")
    _say(args, "  ~/.agentstack/bin/agentstack-peer-mail join")
    _say(args, "Answer yes there only if the fingerprint it shows matches the one above.")
    return 0


def _read_code(args: argparse.Namespace) -> str:
    if args.code and args.code != "-":
        return str(args.code)
    if sys.stdin.isatty() and not args.json:
        print("Paste the code from the other computer, then press Enter:", flush=True)
    line = sys.stdin.readline()
    if not line.strip():
        raise ValueError("No code was given. Paste the code that `agentstack-peer-mail pair` printed on the other computer.")
    return line


def _confirm_trust(args: argparse.Namespace, code: Any) -> None:
    """A person compares the fingerprint before this computer trusts the other one.

    Unless it is Mail only, a joined computer can start agents here, type into their
    terminals and read their conversations, so a swapped code must not slip through unseen.
    """
    from .peer_mail_pair import PairError, current_pin, fingerprint_matches, short_fingerprint

    current = current_pin(code.label, config=args.config)
    if current == code.cert_sha256:
        return  # already trusted; this join grants nothing new
    if current:
        _say(args, f"This replaces {code.label}'s current certificate ({short_fingerprint(current)}).")
    if args.fingerprint:
        if not fingerprint_matches(args.fingerprint, code.cert_sha256):
            raise PairError(
                f"--fingerprint {args.fingerprint} does not match this code. Nothing was changed; "
                f"get the code again from {code.label}."
            )
        return
    if args.yes:
        return
    if args.json or not sys.stdin.isatty():
        raise PairError(
            f"Check the fingerprint first: add --fingerprint <the Fingerprint shown by pair on {code.label}>. "
            "Nothing was changed."
        )
    try:
        answer = input(
            f"Does {short_fingerprint(code.cert_sha256)} match the Fingerprint on {code.label}'s screen? [y/N] "
        )
    except EOFError:
        answer = ""
    if answer.strip().lower() not in {"y", "yes"}:
        raise PairError("Not joined. Nothing was changed.")


def _cmd_join(args: argparse.Namespace) -> int:
    from .peer_mail_pair import decode_code, join, short_fingerprint

    code_text = _read_code(args)
    code = decode_code(code_text)
    _say(args, f"Other computer: {code.label}  ({code.base_url})")
    _say(args, f"Fingerprint:    {short_fingerprint(code.cert_sha256)}")
    _confirm_trust(args, code)

    def on_restart() -> None:
        _say(args, "Restarting ORRERY Mail (mail on this computer pauses for a few seconds)...")

    def on_wait(result: Any) -> None:
        _say(args, f"Waiting for {code.label} (up to {int(args.wait)} s): {result.message}")

    result = join(
        code_text,
        config=args.config,
        restart=not args.no_restart,
        wait_seconds=args.wait,
        on_wait=on_wait,
        on_restart=on_restart,
        access=args.access,
    )
    reachable = result.get("reachable") or {}
    if args.json:
        _print_json(result)
    else:
        if not result["changed"]:
            _say(args, f"{code.label} was already joined with this code; nothing changed.")
        if result["updated_from"]:
            _say(args, f"Replaced {code.label}'s previous certificate ({result['updated_from']}).")
        if result["renamed_from"]:
            _say(args, f"Removed the old name(s) for the same computer: {', '.join(result['renamed_from'])}.")
        if result["restart_needed"]:
            _say(args, "Saved. Restart ORRERY Mail to connect: agentstack-mailctl restart")
        elif reachable.get("ok"):
            agents = reachable.get("agents")
            _say(
                args,
                f"Connected: {code.label} answers ({agents} agent(s) there). "
                f"Agents here can now send to <name>@{code.label}.",
            )
        else:
            _say(args, f"Saved, but {code.label} does not answer yet: {reachable.get('message', '')}")
            _say(args, "Check again later with: ~/.agentstack/bin/agentstack-peer-mail status")
        other = "full" if result["access"] == "mail" else "mail"
        _say(
            args,
            f"{code.label} has {_ACCESS_NAMES[result['access']]} to this computer. For {_ACCESS_NAMES[other]}: "
            f"~/.agentstack/bin/agentstack-peer-mail access {code.label} {other}",
        )
    if result["restart_needed"]:
        return 0
    return 0 if reachable.get("ok") else EXIT_NOT_REACHABLE


def _cmd_access(args: argparse.Namespace) -> int:
    from .peer_mail_pair import set_access

    result = set_access(args.label, args.level, config=args.config)
    if args.json:
        _print_json(result)
    else:
        _say(args, f"{result['peer']} now has {_ACCESS_NAMES[result['access']]} to this computer.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    from .peer_mail_pair import status

    result = status(config=args.config, check=not args.no_check)
    if args.json:
        _print_json(result)
        return 0 if result["ok"] else EXIT_NOT_REACHABLE
    if not result["configured"]:
        _say(args, "Peer Mail is not set up on this computer. Start with: agentstack-peer-mail pair --label <name>")
        return EXIT_NOT_REACHABLE
    state = "on" if result["enabled"] else "off (no computer joined yet)"
    _say(args, f"This computer:  {result['label']}  ({result['url']})  Peer Mail {state}")
    _say(args, f"Fingerprint:    {result['fingerprint_short']}")
    _say(args, f"Valid until:    {result['expires']} ({result['days_left']} days)")
    for peer in result["peers"]:
        line = f"  {peer['label']}  {peer['url']}  {peer['fingerprint_short']}  until {peer.get('expires') or '?'}"
        line += f"  {_ACCESS_NAMES[peer['access']]}"
        reach = peer.get("reachable")
        if reach is not None:
            line += "  OK" if reach["ok"] else f"  NOT REACHABLE: {reach['message']}"
            if reach["ok"]:
                line += f" ({reach.get('agents', 0)} agent(s))"
        _say(args, line)
    if not result["peers"]:
        _say(args, "No other computer is joined yet.")
    return 0 if result["ok"] else EXIT_NOT_REACHABLE


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentstack-peer-mail",
        description=(
            "Connect this computer's ORRERY Mail to another computer. "
            "Run `pair` on both, then `join` each other's code."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", default=None, help="peer-mail.json to use (default: beside the Mail database)")
        p.add_argument("--json", action="store_true", help="Print the result as JSON")

    p_pair = sub.add_parser(
        "pair",
        help="Prepare this computer and print its connection code",
        description=(
            "Make this computer's certificate when needed and print the one-line code for the other computer. "
            "Run it again at any time to show the code; it renews a certificate that is expired or about to expire."
        ),
    )
    p_pair.add_argument("--label", default=None, help="Name for this computer, such as mac or wsl (needed the first time)")
    p_pair.add_argument(
        "--ip",
        default=None,
        help="Numeric IP to listen on: auto (Tailscale, the default the first time), a LAN IP, or 127.0.0.1 for an SSH tunnel",
    )
    p_pair.add_argument("--port", type=int, default=None, help="Port to listen on (default 18766)")
    p_pair.add_argument("--days", type=int, default=90, help="Certificate validity in days for a new certificate (default 90)")
    p_pair.add_argument("--renew", action="store_true", help="Make a new certificate even if the current one is valid")
    p_pair.add_argument("--no-restart", action="store_true", help="Do not restart ORRERY Mail after renewing")
    common(p_pair)
    p_pair.set_defaults(func=_cmd_pair)

    p_join = sub.add_parser(
        "join",
        help="Add the other computer from its code, restart Mail and check the connection",
        description=(
            "Add the computer whose code you paste, keep the computers already joined, restart ORRERY Mail, "
            "and wait until the other computer answers."
        ),
    )
    p_join.add_argument("code", nargs="?", default=None, help="The code printed by pair on the other computer (or paste it when asked)")
    p_join.add_argument(
        "--fingerprint",
        default=None,
        help="The Fingerprint that pair showed on the other computer; needed when there is no terminal to ask in",
    )
    p_join.add_argument("--yes", action="store_true", help="Trust the code without comparing fingerprints (tests and scripts)")
    p_join.add_argument("--wait", type=float, default=120.0, help="Seconds to wait for the other computer to answer (default 120)")
    p_join.add_argument(
        "--access",
        choices=("mail", "full"),
        default=None,
        help="What it may do here: mail (Mail only) or full (default for a new computer; joining again keeps the level)",
    )
    p_join.add_argument("--no-restart", action="store_true", help="Save only; restart ORRERY Mail yourself")
    common(p_join)
    p_join.set_defaults(func=_cmd_join)

    p_access = sub.add_parser(
        "access",
        help="Choose what a joined computer may do here: Mail only or Full access",
        description=(
            "mail: agents exchange Mail, and it sees only each agent's name, harness and whether it is running. "
            "full: it can also read, type and start agents here. Applies from its next request; no restart."
        ),
    )
    p_access.add_argument("label", help="The joined computer, as shown by status")
    p_access.add_argument("level", choices=("mail", "full"))
    common(p_access)
    p_access.set_defaults(func=_cmd_access)

    p_status = sub.add_parser("status", help="Show this computer's code details and check each joined computer")
    p_status.add_argument("--no-check", action="store_true", help="Do not contact the other computers")
    common(p_status)
    p_status.set_defaults(func=_cmd_status)

    p_tls = sub.add_parser(
        "init-tls",
        help="Generate a self-signed ECDSA P-256 mTLS cert (serverAuth + clientAuth) and 0600 key (manual setup)",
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
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    except Exception as exc:
        if getattr(args, "command", "") == "init-tls" or getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"agentstack-peer-mail: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
