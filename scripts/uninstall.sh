#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${AGENTSTACK_HOME:-$HOME/.agentstack}"
MANIFEST="$INSTALL_DIR/install-state.json"
MERGE_TOOL="$INSTALL_DIR/bin/agentstack-merge-settings"
MCP_MERGE_TOOL="$INSTALL_DIR/bin/agentstack-merge-claude-mcp"
DRY_RUN=false
PURGE_DATA=false

usage() {
  cat <<'EOF'
Usage: uninstall.sh [--dry-run] [--purge-data] [--install-dir PATH]

Uninstalls only files, services, and manifest-recorded settings changes from
install-state.json. By default, ORRERY Mail state, database, and runtime logs are
retained. Use --purge-data to remove exact retained paths recorded in the
manifest.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)
      DRY_RUN=true
      shift
      ;;
    --purge-data)
      PURGE_DATA=true
      shift
      ;;
    --install-dir)
      INSTALL_DIR="$2"
      MANIFEST="$INSTALL_DIR/install-state.json"
      MERGE_TOOL="$INSTALL_DIR/bin/agentstack-merge-settings"
      MCP_MERGE_TOOL="$INSTALL_DIR/bin/agentstack-merge-claude-mcp"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -f "$MANIFEST" ]]; then
  echo "No manifest found: $MANIFEST" >&2
  exit 1
fi

if [[ -f "$SCRIPT_DIR/lib/merge_settings.py" ]]; then
  MERGE_TOOL="$SCRIPT_DIR/lib/merge_settings.py"
fi
if [[ ! -x "$MCP_MERGE_TOOL" && -f "$SCRIPT_DIR/lib/merge_claude_mcp.py" ]]; then
  MCP_MERGE_TOOL="$SCRIPT_DIR/lib/merge_claude_mcp.py"
fi

# env.sh is removed below, so read the work folder first.
# The line is only for the closing note: a missing or odd env.sh must not stop the uninstall.
PROJECT_FOLDER="$({ sed -n 's/^export AGENTSTACK_PROJECT_KEY=//p' "$INSTALL_DIR/env.sh" 2>/dev/null | head -n 1 | tr -d "'\"" ; } || true)"

python3 - "$MANIFEST" "$DRY_RUN" "$PURGE_DATA" "$MERGE_TOOL" \
  "$MCP_MERGE_TOOL" "$SCRIPT_DIR/lib/install_examples.py" "$SCRIPT_DIR/../dashboard/systemd_dashboard.py" \
  "$SCRIPT_DIR/../bin/lib/bundled_skill_links.py" <<'PY'
import importlib.util
import json
import os
import pathlib
import re
import runpy
import shutil
import signal
import subprocess
import sys

manifest_path = pathlib.Path(sys.argv[1]).expanduser()
dry_run = sys.argv[2] == "true"
purge_data = sys.argv[3] == "true"
merge_tool = pathlib.Path(sys.argv[4]).expanduser()
mcp_merge_tool = pathlib.Path(sys.argv[5]).expanduser()

data = json.loads(manifest_path.read_text(encoding="utf-8"))

def say(action, path):
    prefix = "DRY-RUN would" if dry_run else "will"
    print(f"{prefix} {action}: {path}")

def run(argv):
    if dry_run:
        print("DRY-RUN would run: " + " ".join(argv))
        return
    subprocess.run(argv, check=False)

def safe_path(path):
    p = pathlib.Path(path).expanduser()
    s = str(p)
    home = str(pathlib.Path.home())
    if s in ("", "/", home):
        raise RuntimeError(f"refusing unsafe path from manifest: {s!r}")
    return p

def remove_claude_settings():
    install_dir = manifest_path.parent
    runtime = install_dir / "runtime"
    merge_result = runtime / "settings-merge-result.json"
    history = runtime / "settings-installed-entries.json"
    if not data.get("settings_merge") and not merge_result.is_file() and not history.is_file():
        return None
    if not merge_tool.exists():
        raise RuntimeError(f"missing settings merge helper: {merge_tool}")
    import runpy
    helper = runpy.run_path(str(merge_tool))
    read_records = helper["read_merge_records"]
    manifest_records = read_records(str(manifest_path), manifest=True)
    runtime_records = read_records(str(merge_result), missing_ok=True)
    records = manifest_records + runtime_records
    targets = helper["records_by_target"](records)
    for target in sorted(helper["status_line_history_targets"](history, install_dir / "hooks")):
        targets.setdefault(target, [])
    if any(helper["settings_target"](record) is None for record in records):
        raise RuntimeError("manifest or runtime settings record is missing settings_path/hooks_dir")
    try:
        for settings_path, _ in targets:
            helper["require_physical_settings_path"](settings_path)
    except helper["MergeError"] as exc:
        raise SystemExit(str(exc)) from exc
    for settings_path, hooks_dir in targets:
        argv = [
            sys.executable,
            str(merge_tool),
            "--remove",
            "--pinned-settings",
            "--settings",
            str(settings_path),
            "--hooks-dir",
            str(hooks_dir),
            "--backup-dir",
            str(install_dir / "backups"),
            "--manifest",
            str(manifest_path),
            "--existing-result",
            str(merge_result),
            "--installed-entries",
            str(history),
            "--result-json",
            str(runtime / "settings-remove-result.json"),
        ]
        if dry_run:
            argv.append("--dry-run")
        subprocess.run(argv, check=True)
    return merge_result if runtime_records else None

def remove_claude_mcp():
    merge = data.get("claude_mcp_merge")
    if not isinstance(merge, dict) or not merge.get("changed"):
        return
    if not mcp_merge_tool.exists():
        raise RuntimeError(f"missing Claude MCP merge helper: {mcp_merge_tool}")
    install_dir = pathlib.Path(data.get("install_dir", "")).expanduser()
    config_path = merge.get("config_path")
    if not isinstance(config_path, str) or not config_path:
        raise RuntimeError("manifest claude_mcp_merge is missing config_path")
    argv = [
        sys.executable,
        str(mcp_merge_tool),
        "--remove",
        "--config",
        config_path,
        "--backup-dir",
        str(install_dir / "backups"),
        "--manifest",
        str(manifest_path),
        "--result-json",
        str(install_dir / "runtime" / "claude-mcp-remove-result.json"),
    ]
    if dry_run:
        argv.append("--dry-run")
    subprocess.run(argv, check=True)

def remove_gemini():
    install_dir = pathlib.Path(data.get("install_dir", "")).expanduser()
    setup = install_dir / "bin" / "agentstack-gemini-setup"
    if not setup.is_file():
        return
    config = pathlib.Path(os.environ.get("AGENTSTACK_GEMINI_MCP_CONFIG")
                          or pathlib.Path.home() / ".gemini/config/mcp_config.json")
    hooks = config.with_name("hooks.json")
    agents = config.with_name("AGENTS.md")
    present = False
    try:
        present = "orrery-mail" in json.loads(config.read_text(encoding="utf-8")).get("mcpServers", {})
    except (OSError, ValueError, AttributeError):
        pass
    if not present:
        try:
            text = hooks.read_text(encoding="utf-8")
            present = "orrery-user-guard" in text or "orrery-reader" in text
        except OSError:
            pass
    if not present:
        try:
            present = "managed: agentstack-gemini-setup" in agents.read_text(encoding="utf-8")
        except OSError:
            pass
    if not present:
        return
    if dry_run:
        print(f"DRY-RUN would run: {setup} --uninstall")
        return
    result = subprocess.run([str(setup), "--uninstall"],
                            env={**os.environ, "AGENTSTACK_HOME": str(install_dir)},
                            check=False)
    if result.returncode:
        print(f"warning: Gemini setup cleanup failed ({result.returncode}); run {setup} --uninstall",
              file=sys.stderr)

# Before removing services/files, validate and remove only recorded marker spans.
# Older installs without receipts retain the old manual-cleanup notice.
instruction_refs = data.get("instruction_receipts", [])
# A crash after receipt completion but before install-state publication must
# not hide pending work from purge. The fixed ledger remains the sole record.
ledger_root = pathlib.Path(data.get("install_dir", "")) / "backups/instruction-migration"
instruction_refs = sorted(set(instruction_refs) | {str(p) for p in ledger_root.glob("*/*/receipt.json")})
instruction_engine = pathlib.Path(data.get("install_dir", "")) / "bin/lib/instruction_blocks.py"
if instruction_refs:
    import runpy
    engine = runpy.run_path(str(instruction_engine))
    engine["uninstall_recorded"](data["install_dir"], instruction_refs, dry_run=dry_run, purge=purge_data)

for svc in data.get("services", []):
    kind = svc.get("kind")
    if kind == "launchd":
        label = svc.get("label", "")
        run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"])
    elif kind == "systemd-user":
        unit = svc.get("unit", "")
        if unit.endswith(".agentdashboard.service") and not dry_run:
            if pathlib.Path(svc["path"]).name != unit:
                raise SystemExit(f"dashboard manifest does not identify unit {unit}")
            dashboard = manifest_path.parent / "dashboard"
            helper = dashboard / "systemd_dashboard.py"
            if not helper.is_file():
                helper = pathlib.Path(sys.argv[7])
            interpreter = svc.get("interpreter")
            if not interpreter:
                reader = manifest_path.parent / "hooks/installed-env.py"
                if reader.is_file():
                    interpreter = subprocess.check_output([
                        sys.executable, str(reader), "value", "AGENTSTACK_PYTHON",
                        str(manifest_path.parent / "env.sh"),
                    ], text=True)
            checked = subprocess.run([
                sys.executable, str(helper), "inspect", svc["path"],
                str(dashboard / "service_runner.py"), interpreter or sys.executable,
            ], stdout=subprocess.DEVNULL)
            if checked.returncode == 3:  # Unit and fragment are already absent.
                continue
            if checked.returncode != 0:
                raise SystemExit(f"refusing to uninstall the unverified systemd dashboard {unit}")
            subprocess.run(["systemctl", "--user", "disable", "--now", "--", unit], check=True)
        else:
            run(["systemctl", "--user", "disable", "--now", unit])
        run(["systemctl", "--user", "daemon-reload"])
    elif kind == "nohup":
        pidfile = svc.get("pidfile", "")
        if pidfile:
            p = pathlib.Path(pidfile).expanduser()
            if p.exists():
                # agentstack-mailctl writes TWO lines: the pid, then the runner it
                # started (bin/agentstack-mailctl write_pid). int() over the whole
                # file raises, pid falls back to 0, and the mail server keeps
                # running after an uninstall. Parse it the way the controller
                # does, and do not signal a pid that has been recycled into
                # something else.
                recorded_runner = ""
                try:
                    lines = p.read_text(encoding="utf-8").splitlines()
                    pid = int(lines[0].split()[0]) if lines and lines[0].split() else 0
                    recorded_runner = lines[1].strip() if len(lines) > 1 else ""
                except Exception:
                    pid = 0
                if pid > 1 and recorded_runner:
                    try:
                        command = subprocess.run(
                            ["ps", "-ww", "-o", "command=", "-p", str(pid)],
                            capture_output=True, text=True, timeout=10,
                        ).stdout
                    except Exception:
                        command = ""
                    if command and recorded_runner not in command:
                        print(f"skipping pid {pid}: not the recorded runner")
                        pid = 0
                if pid > 1:
                    if dry_run:
                        print(f"DRY-RUN would terminate pid from {p}: {pid}")
                    else:
                        try:
                            os.kill(pid, signal.SIGTERM)
                        except ProcessLookupError:
                            pass

# The phone reader job is created later by `agentstack-mobile`, not by the
# installer, so it is not in the services list. There is one such plist per
# HOME, whichever install wrote it, so stop it and remove it only when it
# belongs to the install being removed: the default install under this HOME,
# a manifest that records it, or a job whose --config is this install's
# mobile.json or whose relay script is inside this install (launchd would keep
# restarting a script that is about to be removed). Uninstalling an install
# elsewhere (--install-dir) leaves it.
MOBILE_LABEL = "org.agentstack.mobile-relay"
mobile_plist = pathlib.Path.home() / f"Library/LaunchAgents/{MOBILE_LABEL}.plist"

def same_path(a, b):
    try:
        return pathlib.Path(a).expanduser().resolve() == pathlib.Path(b).expanduser().resolve()
    except (OSError, RuntimeError, TypeError, ValueError):
        return False

def mobile_job_belongs_here():
    install_dir = manifest_path.parent
    if same_path(install_dir, pathlib.Path.home() / ".agentstack"):
        return True
    if any(same_path(f, mobile_plist) for f in data.get("owned_files", []) if isinstance(f, str)):
        return True
    if any(isinstance(svc, dict) and svc.get("label") == MOBILE_LABEL for svc in data.get("services", [])):
        return True
    try:
        import plistlib
        args = [a for a in plistlib.loads(mobile_plist.read_bytes()).get("ProgramArguments") or [] if isinstance(a, str)]
    except Exception:
        return False
    if "--config" in args[:-1] and same_path(args[args.index("--config") + 1], install_dir / "mobile.json"):
        return True
    try:
        script = pathlib.Path(args[1]).expanduser().resolve()
        return len(args) > 1 and script.is_relative_to(install_dir.resolve())
    except (IndexError, OSError, RuntimeError, ValueError):
        return False

if mobile_plist.is_file() and not mobile_plist.is_symlink() and mobile_job_belongs_here():
    run(["launchctl", "bootout", f"gui/{os.getuid()}/org.agentstack.mobile-relay"])
    if dry_run:
        print(f"DRY-RUN would remove: {mobile_plist}")
    else:
        mobile_plist.unlink(missing_ok=True)

if sys.platform == "linux":
    mobile_systemd = manifest_path.parent / "dashboard/mobile_systemd.py"
    if mobile_systemd.is_file():
        runpy.run_path(str(mobile_systemd))["uninstall"](manifest_path.parent, dry_run=dry_run)

# Opt-in login services for the MCP adapters (`autostart on`). Each unit names the
# checkout it runs from, so the installed copy of this script finds it too.
adapter_scripts = set()
for folder in (".config/systemd/user", "Library/LaunchAgents"):
    for unit_file in (pathlib.Path.home() / folder).glob("org.orrery.mcp.*"):
        if not unit_file.is_file():  # `systemctl --user edit` leaves a .service.d folder
            continue
        text = unit_file.read_text(encoding="utf-8", errors="replace")
        adapter_scripts.update(re.findall(r'[^"<>]+/orrery_chatgpt_mcp/autostart\.py', text))
for script in sorted(adapter_scripts):
    if pathlib.Path(script).is_file():
        runpy.run_path(script)["uninstall"](manifest_path.parent, dry_run=dry_run)
    else:
        print(f"warning: {script} is gone; remove its org.orrery.mcp.* service by hand", file=sys.stderr)

remove_claude_mcp()
settings_result = remove_claude_settings()
remove_gemini()

# Examples have separate content ownership. Run before the library itself is
# removed with the ordinary bin payload; never recursively purge this subtree.
if data.get("example_files") or data.get("example_dirs"):
    # This module lives inside the installed payload. Bytecode caches must not
    # create unowned files that prevent a clean uninstall.
    sys.dont_write_bytecode = True
    example_spec = importlib.util.spec_from_file_location("install_examples", sys.argv[6])
    example_module = importlib.util.module_from_spec(example_spec)
    example_spec.loader.exec_module(example_module)
    example_module.remove_examples(data, dry_run=dry_run)

owned_files = [safe_path(p) for p in data.get("owned_files", [])]
if manifest_path not in owned_files:
    owned_files.append(manifest_path)
if settings_result is not None and settings_result not in owned_files:
    owned_files.append(settings_result)

skills = runpy.run_path(sys.argv[8])
skill_link_paths = {alias for raw in data.get("protected_skill_paths", [])
                   for alias in skills["path_aliases"](safe_path(raw))}
manifest_skill_links = data.get("skill_links", []) + data.get("skill_copies", [])
for record in manifest_skill_links:
    skill_link_paths.update(skills["record_paths"](record))
for record in skills["records"](manifest_path.parent, manifest_skill_links):
    path = safe_path(record["path"])
    skill_link_paths.update(skills["record_paths"](record))
    state = skills["check"](manifest_path.parent, record, remove=not dry_run)
    if state == "owned":
        say("remove owned skill copy" if "file_id" in record else "remove owned skill link", path)
    elif state != "missing":
        kind = "path" if state == "modified" else "link"
        print(f"kept {state} skill {kind}: {path}", file=sys.stderr)

for raw in data.get("managed_harness_roots", []):
    path = safe_path(raw)
    install_root = pathlib.Path(data["install_dir"]).resolve()
    bases = {install_root / "harnesses" / h for h in ("dsh", "hermes")}
    if path.resolve().parent not in bases or path.name == "profiles":
        raise RuntimeError("refusing unexpected managed harness root")
    if not path.exists():
        continue
    receipt = path / ".orrery-managed-install.json"
    if not receipt.is_file() or json.loads(receipt.read_text()).get("complete") is not True:
        raise RuntimeError("managed harness ownership receipt missing; retained root")
    say("remove installer-owned managed harness", path)
    if not dry_run:
        for child in path.iterdir():
            if child.name == "profiles" and child.is_dir() and not child.is_symlink():
                print(f"kept user profiles: {child}")
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        try:
            path.rmdir()
        except OSError:
            pass
        current = path.parent / "current.json"
        if current.is_file() and json.loads(current.read_text()).get("generation") == path.name:
            current.unlink()
        # Empty scaffolding can go; profiles with memories/skills remain.
        for directory in (path.parent / "profiles", path.parent, path.parent.parent):
            try:
                directory.rmdir()
            except OSError:
                pass

for path in owned_files:
    if skills["protected_path"](path, skill_link_paths):
        continue
    say("remove file", path)
    if not dry_run:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except IsADirectoryError:
            raise RuntimeError(f"manifest owned_files entry is a directory: {path}")

if purge_data:
    instruction_backups = pathlib.Path(data.get("install_dir", "")) / "backups/instruction-migration"
    if instruction_refs:
        say("purge private full-file instruction backups", instruction_backups)
        if not dry_run and instruction_backups.exists():
            shutil.rmtree(instruction_backups)
    for raw in data.get("purge_paths", []):
        path = safe_path(raw)
        say("purge exact path", path)
        if not dry_run:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass

for raw in sorted(data.get("owned_dirs", []), key=lambda p: len(str(p)), reverse=True):
    path = safe_path(raw)
    say("remove empty directory", path)
    if not dry_run:
        try:
            path.rmdir()
        except FileNotFoundError:
            pass
        except OSError:
            print(f"kept non-empty directory: {path}", file=sys.stderr)
PY

echo
if [[ "$DRY_RUN" == true ]]; then echo "Left in place (dry run; nothing was removed above):"; else echo "Left in place:"; fi
echo "  source folders  ~/orrery-telemetry, and the folder you cloned this from if elsewhere (remove: rm -rf ~/orrery-telemetry)"
if [[ -n "$PROJECT_FOLDER" ]]; then
  echo "  work folder     $PROJECT_FOLDER   (yours; unrecorded or edited instruction blocks remain for manual review)"
fi
echo "  ORRERY cockpit  ~/orrery   (stop it first, then: rm -rf ~/orrery)"
echo "  uv              ~/.local/bin/uv, if the installer added it"
