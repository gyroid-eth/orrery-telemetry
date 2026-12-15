#!/usr/bin/env python3
"""Build a self-contained local Codex marketplace snapshot."""

from __future__ import annotations

import argparse
import json
import shlex
import shutil
import sys
from pathlib import Path


PLUGIN_NAME = "agentstack-codex-app"
HOOK_MODULES = (
    "__init__.py",
    "hook_entry.py",
    "global_runtime.py",
    "fresh_bridge.py",
    "protocol.py",
)


class SymlinkPathError(RuntimeError):
    pass


def write_mcp_launcher(plugin_destination: Path, integration_root: Path) -> None:
    """Keep the cached MCP entry stable while MCP code lives in the install."""
    runner = integration_root / "plugin" / "scripts" / "run-mcp.sh"
    launcher = plugin_destination / "scripts" / "run-mcp.sh"
    launcher.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        "if [[ -z \"${AGENTSTACK_CODEX_APP_INSTALL_DIR:-}\" ]]; then\n"
        f"  export AGENTSTACK_CODEX_APP_INSTALL_DIR={shlex.quote(str(integration_root))}\n"
        "fi\n"
        f"exec /bin/bash {shlex.quote(str(runner))} \"$@\"\n",
        encoding="utf-8",
    )
    launcher.chmod(0o755)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("integration_root", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--marketplace-name", default="agentstack-local")
    return parser.parse_args()


def copy_tree(source: Path, destination: Path) -> None:
    shutil.copytree(
        source,
        destination,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns(
            "__pycache__",
            "*.pyc",
            ".pytest_cache",
            ".DS_Store",
        ),
    )


def build(
    integration_root: Path,
    destination: Path,
    marketplace_name: str,
) -> Path:
    integration_root = integration_root.expanduser()
    destination = destination.expanduser()
    for path in (integration_root, destination):
        if path.is_symlink():
            raise SymlinkPathError(str(path))
    integration_root = integration_root.resolve()
    destination = destination.resolve()
    plugin_source = integration_root / "plugin"
    source_package = integration_root / "src"
    schemas = integration_root / "schemas"
    for required in (
        plugin_source / ".codex-plugin" / "plugin.json",
        plugin_source / ".mcp.json",
        plugin_source / "scripts" / "run-mcp.sh",
        source_package / "agentstack_codex_app" / "mcp_server.py",
        schemas / "migrations" / "001_delivery_state.sql",
        *(source_package / "agentstack_codex_app" / name for name in HOOK_MODULES),
    ):
        if not required.is_file():
            raise SystemExit(f"missing marketplace input: {required}")
    if not marketplace_name or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789-"
        for character in marketplace_name
    ):
        raise SystemExit("marketplace name must use lowercase letters, digits, and hyphens")

    shared_loader = source_package / "agentstack_codex_app" / "_global-client-loader.sh"
    if not shared_loader.is_file():
        shared_loader = Path(__file__).resolve().parents[1] / "bin" / "lib" / "global-client-loader.sh"
    if not shared_loader.is_file():
        raise SystemExit("GLOBAL_ENTRY_UNAVAILABLE: missing shared client loader")
    if destination.exists():
        shutil.rmtree(destination)
    plugin_destination = destination / "plugins" / PLUGIN_NAME
    copy_tree(plugin_source, plugin_destination)
    hook_package = plugin_destination / "src" / "agentstack_codex_app"
    hook_package.mkdir(parents=True, exist_ok=True)
    for name in HOOK_MODULES:
        shutil.copyfile(source_package / "agentstack_codex_app" / name, hook_package / name)
    shutil.copyfile(shared_loader, hook_package / "_global-client-loader.sh")
    write_mcp_launcher(plugin_destination, integration_root)

    manifest = json.loads(
        (plugin_destination / ".codex-plugin" / "plugin.json").read_text(
            encoding="utf-8"
        )
    )
    if manifest.get("name") != PLUGIN_NAME:
        raise SystemExit("plugin manifest name does not match bundle directory")

    marketplace = destination / ".agents" / "plugins" / "marketplace.json"
    marketplace.parent.mkdir(parents=True, exist_ok=True)
    marketplace.write_text(
        json.dumps(
            {
                "name": marketplace_name,
                "interface": {"displayName": "AgentStack Local"},
                "plugins": [
                    {
                        "name": PLUGIN_NAME,
                        "source": {
                            "source": "local",
                            "path": f"./plugins/{PLUGIN_NAME}",
                        },
                        "policy": {
                            "installation": "AVAILABLE",
                            "authentication": "ON_INSTALL",
                        },
                        "category": "Productivity",
                    }
                ],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return marketplace


def main() -> int:
    args = parse_args()
    try:
        marketplace = build(
            args.integration_root,
            args.destination,
            args.marketplace_name,
        )
    except SymlinkPathError as exc:
        print(f"warning: marketplace snapshot path is a symlink; not replaced: {exc}", file=sys.stderr)
        return 3
    print(marketplace)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
