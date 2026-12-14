#!/usr/bin/env python3
"""On-demand, read-only storage inventory (Python 3.11+, Git, du).

Example: python3 scripts/storage-report.py --repo /path/to/repository --json
Add --dashboard-url http://127.0.0.1:8770 for one live-agent observation.
The default install is ~/.agentstack; --install-dir selects another install.
Deployment candidates are read only from the default mail-service/candidates
location under the selected install, not from a custom service root.
Archive discovery reads the manifest's service env as data. Use --archive
when that configuration is unavailable. No settings or Git indexes are written.
Unknown sizes and creation times remain null. No deletion safety is inferred.
"""
import argparse
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.parse
import urllib.request


def command(args, timeout=30):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0",
               GIT_TRACE="0", GIT_TRACE2="0", GIT_TRACE2_PERF="0", GIT_TRACE2_EVENT="0")
    return subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                          timeout=timeout, check=True).stdout.decode("utf-8", "surrogateescape")


def git(path, *args):
    return command(["git", "--no-optional-locks", "-c", "core.fsmonitor=false",
                    "-c", "core.untrackedCache=false", "-C", str(path), *args])


def external_filters(path):
    try:
        return bool(git(path, "config", "--get-regexp", r"^filter\..*\.(clean|process)$").strip())
    except subprocess.CalledProcessError as exc:
        if exc.returncode == 1:
            return False
        return None
    except (OSError, subprocess.SubprocessError):
        return None


def size(path):
    if path is None:
        return {"path": None, "allocated_bytes": None, "reason": "not_configured"}
    result = {"path": str(path), "allocated_bytes": None, "reason": None}
    try:
        if path.is_symlink():
            result["reason"] = "symlink_not_followed"
        else:
            result["allocated_bytes"] = int(command(["du", "-sk", str(path)], 120).split()[0]) * 1024
    except (OSError, subprocess.SubprocessError, ValueError, IndexError):
        result["reason"] = "measurement_unavailable"
    return result


def created_at(path):
    try:
        stamp = getattr(path.stat(), "st_birthtime", None)
        if stamp is None and sys.platform.startswith("linux"):
            stamp = int(command(["stat", "-c", "%W", str(path)]).strip())
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp and stamp > 0 else None
    except (OSError, subprocess.SubprocessError, ValueError, OverflowError):
        return None


def configured_archive(install_dir):
    """Read only the configured archive path; never execute the service env."""
    try:
        manifest = json.loads((install_dir / "install-state.json").read_text())
        env_file = manifest["agent_mail"]["service_env"]
        if not isinstance(env_file, str) or not Path(env_file).is_absolute():
            return None
        values = []
        for line in Path(env_file).read_text().splitlines():
            name, separator, value = line.partition("=")
            if separator and name == "AGENTSTACK_MAIL_STORAGE_ROOT":
                values.append(value)
        if len(values) == 1 and Path(values[0]).is_absolute():
            return Path(values[0])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def agents(url):
    """One local API observation; unavailable/unsupported data stays unknown."""
    if not url:
        return None
    parsed = urllib.parse.urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise ValueError("--dashboard-url must be a loopback HTTP base URL")
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(url.rstrip("/") + "/api/agents?scope=live", timeout=5) as response:
            payload = json.loads(response.read(8 * 1024 * 1024 + 1))
        rows = payload["agents"]
        if (not isinstance(rows, list) or payload.get("truncated") or payload.get("error")
                or payload.get("ok") is False or payload.get("degraded")
                or any(not isinstance(row, dict) or not isinstance(row.get("running"), bool) for row in rows)):
            return None
        return rows
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return None


def associations(path, rows):
    if rows is None:
        return {"status": "unknown", "matches": []}
    matches, incomplete = [], False
    for row in rows:
        if not row["running"]:
            continue
        cwd = row.get("cwd")
        name = row.get("name")
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not isinstance(name, str):
            incomplete = True
            continue
        try:
            Path(cwd).resolve().relative_to(path.resolve())
        except (OSError, RuntimeError):
            incomplete = True
            continue
        except ValueError:
            continue
        matches.append({"name": name, "cwd": cwd})
    return {"status": "incomplete" if incomplete else "observed", "matches": matches}


def worktrees(repo, rows):
    report = {"repository": str(repo), "reason": None, "worktrees": []}
    try:
        raw = git(repo, "worktree", "list", "--porcelain", "-z")
    except (OSError, subprocess.SubprocessError):
        report["reason"] = "worktree_list_unavailable"
        return report
    for block in raw.split("\0\0"):
        if not block:
            continue
        fields = {}
        for item in block.strip("\0").split("\0"):
            key, _, value = item.partition(" ")
            fields[key] = value
        if "worktree" not in fields:
            continue
        path = Path(fields["worktree"])
        entry = {**size(path), "git_worktree": fields,
                 "git_status": None, "git_status_reason": None,
                 "git_status_submodules": "not_inspected",
                 "running_agents": associations(path, rows)}
        try:
            unavailable = ("prunable" in fields or path.is_symlink()
                           or (path / ".git").is_symlink() or not (path / ".git").exists())
        except OSError:
            unavailable = True
        if unavailable:
            entry["git_status_reason"] = "worktree_unavailable"
        else:
            filters = external_filters(path)
            if filters is not False:
                entry["git_status_reason"] = "external_filter_configured" if filters else "filter_config_unavailable"
            else:
                try:
                    entry["git_status"] = git(path, "status", "--porcelain=v1", "--untracked-files=normal",
                                              "--ignore-submodules=all").splitlines()
                except (OSError, subprocess.SubprocessError):
                    entry["git_status_reason"] = "status_unavailable"
        report["worktrees"].append(entry)
    return report


def candidates(install_dir):
    root = install_dir / "mail-service" / "candidates"
    result = {"path": str(root), "reason": None, "entries": []}
    try:
        paths = sorted(root.iterdir())
    except OSError:
        result["reason"] = "candidate_list_unavailable"
        return result
    for path in paths:
        result["entries"].append({**size(path), "created_at": None if path.is_symlink() else created_at(path)})
    return result


def display(report):
    print("Read-only observation; this report does not establish whether anything can be deleted.")
    print("Sizes: du -sk allocated KiB × 1024 (bytes); shared Git data and hard links may overlap.")
    for repo in report["repositories"]:
        print(f"\nRepository: {repo['repository']}")
        if repo["reason"]:
            print("  unknown:", repo["reason"])
        for entry in repo["worktrees"]:
            amount = entry["allocated_bytes"]
            print(f"  {json.dumps(entry['path'], ensure_ascii=True)}: {amount if amount is not None else 'unknown'} bytes")
            print("    worktree:", json.dumps(entry["git_worktree"], ensure_ascii=True))
            print("    status (submodule contents not inspected):",
                  json.dumps(entry["git_status"], ensure_ascii=True) if entry["git_status"] is not None
                  else "unknown: " + entry["git_status_reason"])
            print("    running agents:", json.dumps(entry["running_agents"], ensure_ascii=True))
    print("\nMail archive:", json.dumps(report["mail_archive"], ensure_ascii=True))
    print("\nDeployment candidates (includes current candidates; age is not deletion permission):")
    if report["deployment_candidates"]["reason"]:
        print("  unknown:", report["deployment_candidates"]["reason"])
    for entry in report["deployment_candidates"]["entries"]:
        print(" ", json.dumps(entry, ensure_ascii=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, action="append", required=True,
                        help="Git repository to inspect; repeat for multiple repositories")
    parser.add_argument("--install-dir", type=Path, default=Path.home() / ".agentstack")
    parser.add_argument("--archive", type=Path, help="Explicit archive path if not recorded in the install manifest")
    parser.add_argument("--dashboard-url", help="Optional local Dashboard base URL for one live-agent observation")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON; unknown values are null or carry a reason")
    args = parser.parse_args(argv)
    try:
        rows = agents(args.dashboard_url)
    except ValueError as exc:
        parser.error(str(exc))
    install = args.install_dir.expanduser().absolute()
    archive = args.archive.expanduser().absolute() if args.archive else configured_archive(install)
    report = {"observed_at": datetime.now(timezone.utc).isoformat(),
              "size_basis": "du -sk allocated KiB multiplied by 1024; no sum across paths",
              "agent_observation": "available" if rows is not None else "unknown",
              "repositories": [worktrees(repo.expanduser().absolute(), rows) for repo in args.repo],
              "mail_archive": size(archive), "deployment_candidates": candidates(install)}
    if args.json:
        print(json.dumps(report, ensure_ascii=True, indent=2))
    else:
        display(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
