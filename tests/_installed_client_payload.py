"""Build complete client libraries from the installer's own payload declarations.

Partial-install and missing-helper tests deliberately do not use this helper.
Fixture stubs already present in the destination remain under the test's control.
"""
from pathlib import Path
import re
import shutil
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]


def _installer_text() -> str:
    return (ROOT / "scripts/install.sh").read_text(encoding="utf-8")


def _function(text: str, name: str) -> str:
    match = re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", text, re.DOTALL | re.MULTILINE)
    assert match, f"{name} missing from scripts/install.sh"
    return match.group(0)


def _payload_declaration(text: str) -> str:
    return text[text.index("RUNTIME_SCHEMA_SOURCE="):text.index("\nis_gemini_runtime_file()")]


def run_install_payload(install_dir: Path, *, tier: str = "tier1", dry_run: bool = False,
                        env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """Run scripts/install.sh's own install_payload into ``install_dir``."""
    text = _installer_text()
    functions = "\n".join([_payload_declaration(text)] + [
        _function(text, name) for name in (
            "copy_tree", "is_gemini_runtime_file", "copy_core_tree",
            "install_child_mcp_proxy", "install_payload")
    ])
    script = "\n".join([
        "set -euo pipefail",
        'plan() { printf "%s\\n" "$*"; }',
        'warn() { printf "warning: %s\\n" "$*" >&2; }',
        'REPO_ROOT="$1"; INSTALL_DIR="$2"; TIER="$3"; DRY_RUN="$4"; PYTHON_BIN="$5"',
        'SCRIPT_DIR="$REPO_ROOT/scripts"',
        'MERGE_SETTINGS_SCRIPT="$SCRIPT_DIR/lib/merge_settings.py"',
        'MERGE_CLAUDE_MCP_SCRIPT="$SCRIPT_DIR/lib/merge_claude_mcp.py"',
        'HOOKS_DIR="$INSTALL_DIR/hooks"; SKILLS_DIR="$INSTALL_DIR/skills"',
        'DASHBOARD_DIR="$INSTALL_DIR/dashboard"; BIN_DIR="$INSTALL_DIR/bin"',
        functions,
        # The installer creates these directories before install_payload.
        'if [[ "$DRY_RUN" != true ]]; then mkdir -p "$HOOKS_DIR" "$SKILLS_DIR" "$DASHBOARD_DIR" "$BIN_DIR"; fi',
        "install_payload",
    ])
    return subprocess.run(
        ["/bin/bash", "-c", script, "install-payload", str(ROOT), str(install_dir),
         tier, "true" if dry_run else "false", sys.executable],
        env=env, text=True, capture_output=True, check=False,
    )


def runtime_contract_sources() -> tuple[str, ...]:
    text = _installer_text()
    declaration = re.search(
        r"^RUNTIME_SCHEMA_SOURCE=.*\n"
        r"RUNTIME_CLIENT_CONTRACT_SOURCES=\(\n.*?^\)\n",
        text, re.MULTILINE | re.DOTALL,
    )
    assert declaration, "installer client payload declaration missing"
    declared = re.findall(r'"\$REPO_ROOT/([^"\n]+)"', declaration.group())
    return tuple(declared)


def client_library_sources() -> tuple[str, ...]:
    text = _installer_text()
    direct = re.findall(
        r'cp "\$REPO_ROOT/(bin/lib/[^"\n]+)" "\$BIN_DIR/lib/[^"\n]+"', text
    )
    # Exactly one payload entry is optional until its part lands: the
    # installer copies scope_migrate_checks.py only when the file exists. Any
    # other missing copy source is a broken payload and must fail the fixture.
    optional = {"bin/lib/scope_migrate_checks.py"}
    missing = [
        relative for relative in direct
        if relative not in optional and not (ROOT / relative).is_file()
    ]
    assert not missing, f"installer client payload is missing: {missing}"
    direct = [relative for relative in direct if (ROOT / relative).is_file()]
    sources = tuple(dict.fromkeys(direct + list(runtime_contract_sources())))
    assert sources and len({Path(p).name for p in sources}) == len(sources)
    return sources


def copy_client_library(install_root: Path) -> None:
    library = install_root / "bin/lib"
    library.mkdir(parents=True, exist_ok=True)
    for relative in client_library_sources():
        target = library / Path(relative).name
        if not target.exists():
            shutil.copy2(ROOT / relative, target)

    # The launcher's identity policy is in the installer's core hooks payload.
    # Complete custom layouts include it; deliberately partial tests stay partial.
    assert 'copy_core_tree "$REPO_ROOT/hooks" "$HOOKS_DIR" "hooks"' in _installer_text()
    hooks=install_root/'hooks';hooks.mkdir(parents=True,exist_ok=True)
    for name in ('session-identity-policy.sh','project-context.sh','installed-env.py','pane-name.py','notification_key.py'):
        target=hooks/name
        if not target.exists():shutil.copy2(ROOT/'hooks'/name,target)
