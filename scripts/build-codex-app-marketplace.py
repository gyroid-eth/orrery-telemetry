#!/usr/bin/env python3
"""Build a self-contained local Codex marketplace snapshot."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path


PLUGIN_NAME = "agentstack-codex-app"
HOOK_MODULES = (
    "__init__.py",
    "hook_entry.py",
    "protocol.py",
)


class SymlinkPathError(RuntimeError):
    pass


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def write_mcp_launcher(plugin_destination: Path, integration_root: Path) -> None:
    """Keep the cached MCP entry stable while MCP code lives in the install."""
    runner = integration_root / "plugin" / "scripts" / "run-mcp.sh"
    _write_executable(
        plugin_destination / "scripts" / "run-mcp.sh",
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "if [[ -z \"${AGENTSTACK_CODEX_APP_INSTALL_DIR:-}\" ]]; then\n"
        f"  export AGENTSTACK_CODEX_APP_INSTALL_DIR={shlex.quote(str(integration_root))}\n"
        "fi\n"
        f"exec /bin/bash {shlex.quote(str(runner))} \"$@\"\n",
    )


def write_thin_launchers(plugin_destination: Path, integration_root: Path) -> None:
    """Emit deterministic thin launchers so the cached snapshot stays immutable."""
    scripts_dir = plugin_destination / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    write_mcp_launcher(plugin_destination, integration_root)
    plugin_scripts = integration_root / "plugin" / "scripts"
    q_install = shlex.quote(str(integration_root))
    _write_executable(
        scripts_dir / "run-hook.sh",
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "if [[ -z \"${AGENTSTACK_CODEX_APP_INSTALL_DIR:-}\" ]]; then\n"
        f"  export AGENTSTACK_CODEX_APP_INSTALL_DIR={q_install}\n"
        "fi\n"
        f"_ags_target={shlex.quote(str(plugin_scripts / 'run-hook.sh'))}\n"
        "if [[ -f \"$_ags_target\" && -r \"$_ags_target\" ]]; then\n"
        "  exec /bin/bash \"$_ags_target\" \"$@\"\n"
        "fi\n"
        "echo \"agentstack codex hook runner unavailable: $_ags_target\" >&2\n"
        "exit 0\n",
    )
    _write_executable(
        scripts_dir / "run-reservation-guard.sh",
        "#!/bin/bash\n"
        f"_ags_target={shlex.quote(str(plugin_scripts / 'run-reservation-guard.sh'))}\n"
        "if [[ -f \"$_ags_target\" && -r \"$_ags_target\" ]]; then\n"
        "  exec /bin/bash \"$_ags_target\" \"$@\"\n"
        "fi\n"
        "echo \"CODEX RESERVATION GUARD unavailable: refresh the core installation and plugin, then review /hooks.\" >&2\n"
        "exit 2\n",
    )
    _write_executable(
        scripts_dir / "run-key-read-guard.sh",
        "#!/bin/bash\n"
        f"_ags_target={shlex.quote(str(plugin_scripts / 'run-key-read-guard.sh'))}\n"
        "if [[ -f \"$_ags_target\" && -r \"$_ags_target\" ]]; then\n"
        "  exec /bin/bash \"$_ags_target\" \"$@\"\n"
        "fi\n"
        "PAYLOAD=\"$(cat)\"\n"
        "case \"$PAYLOAD\" in\n"
        "  *find-generic-password*-w*|*find-generic-password*-g*|*secret-tool*lookup*|*secret-tool*search*)\n"
        "    echo 'LOCAL_MODEL_KEY_READ_UNAVAILABLE: refresh the core installation and review /hooks.' >&2\n"
        "    exit 2 ;;\n"
        "esac\n"
        "exit 0\n",
    )
    _write_executable(
        scripts_dir / "run-shell-reservation-guard.sh",
        "#!/bin/bash\n"
        f"_ags_target={shlex.quote(str(plugin_scripts / 'run-shell-reservation-guard.sh'))}\n"
        "if [[ -f \"$_ags_target\" && -r \"$_ags_target\" ]]; then\n"
        "  exec /bin/bash \"$_ags_target\" \"$@\"\n"
        "fi\n"
        "echo \"Codex shell reservation guard unavailable: $_ags_target\" >&2\n"
        "exit 0\n",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("integration_root", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--marketplace-name", default="agentstack-local")
    return parser.parse_args()


def _listing_with_entry(marketplace: Path, name: str, entry: dict) -> dict:
    """Return the marketplace listing with only this plugin's row replaced."""
    try:
        listing = json.loads(marketplace.read_text(encoding="utf-8"))
        rows = listing["plugins"]
        names = [row.get("name") for row in rows]
    except FileNotFoundError:
        listing, rows, names = {}, [], []
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        raise SystemExit(f"could not read the marketplace listing; left unchanged: {marketplace}: {exc}")
    kept = [row for row in rows if row.get("name") != PLUGIN_NAME]
    kept.insert(names.index(PLUGIN_NAME) if PLUGIN_NAME in names else len(kept), entry)
    return {
        **listing,
        "name": name,
        "interface": {"displayName": "AgentStack Local"},
        "plugins": kept,
    }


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
        plugin_source / "hooks" / "hooks.json",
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

    manifest = json.loads(
        (plugin_source / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    if manifest.get("name") != PLUGIN_NAME:
        raise SystemExit("plugin manifest name does not match bundle directory")
    manifest.pop("skills", None)

    plugin_destination = destination / "plugins" / PLUGIN_NAME
    marketplace = destination / ".agents" / "plugins" / "marketplace.json"
    for path in (plugin_destination.parent, destination / ".agents", marketplace.parent, marketplace):
        if path.is_symlink():
            raise SymlinkPathError(str(path))
    entry = {
        "name": PLUGIN_NAME,
        "source": {"source": "local", "path": f"./plugins/{PLUGIN_NAME}"},
        "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
        "category": "Productivity",
    }
    listing = _listing_with_entry(marketplace, marketplace_name, entry)

    # Other plugins can share this marketplace: replace only ours, and build it
    # beside the marketplace so a failure leaves the previous one in place.
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".marketplace-build-", dir=destination.parent))
    staged_plugin, previous = staging / "new", staging / "previous"
    try:
        (staged_plugin / ".codex-plugin").mkdir(parents=True)
        (staged_plugin / ".codex-plugin" / "plugin.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
        )
        shutil.copyfile(plugin_source / ".mcp.json", staged_plugin / ".mcp.json")
        (staged_plugin / "hooks").mkdir()
        shutil.copyfile(
            plugin_source / "hooks" / "hooks.json",
            staged_plugin / "hooks" / "hooks.json",
        )
        write_thin_launchers(staged_plugin, integration_root)
        staged_listing = staging / "marketplace.json"
        staged_listing.write_text(json.dumps(listing, indent=2) + "\n", encoding="utf-8")

        plugin_destination.parent.mkdir(parents=True, exist_ok=True)
        marketplace.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(plugin_destination):
            os.replace(plugin_destination, previous)
        os.replace(staged_plugin, plugin_destination)
        os.replace(staged_listing, marketplace)
    except BaseException:
        if os.path.lexists(previous):
            if os.path.lexists(plugin_destination):
                os.replace(plugin_destination, staged_plugin)
            os.replace(previous, plugin_destination)
        shutil.rmtree(staging, ignore_errors=True)
        raise
    shutil.rmtree(staging, ignore_errors=True)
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
