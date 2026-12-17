"""Offline cleanup of installer-owned generations. Stop launches and updates first."""
import argparse
from functools import lru_cache
from inspect import signature
import runpy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import secrets
import sys
import fcntl
from contextlib import contextmanager


def unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate record key")
    return result


def read(path, private=False):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"unsafe or missing record {path}")
    info = path.stat()
    if info.st_uid != os.getuid() or (private and info.st_mode & 0o077):
        raise ValueError(f"unsafe record permissions {path}")
    data = json.loads(path.read_text(), object_pairs_hook=unique)
    if not isinstance(data, dict):
        raise ValueError(f"invalid record {path}")
    return data


def paths(value, cwd, *, argv=False):
    if isinstance(value, dict):
        for item in value.values():
            yield from paths(item, cwd, argv=argv)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from paths(item, cwd, argv=argv)
    elif isinstance(value, str):
        for token in ([value] if argv else {value, *value.split()}):
            if not argv:
                token = token.strip("'\"")
            if token.startswith("-") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", token):
                token = token.partition("=")[2]
            if not token or "://" in token:
                continue
            for part in ([token] if argv else token.split(":")):
                if not part:
                    continue
                path = Path(part).expanduser() if part.startswith("~/") else Path(part)
                if not path.is_absolute():
                    if cwd is None:
                        raise ValueError("unknown process working directory")
                    path = cwd / path
                # Keep the containing venv even if bin/python links outside it.
                yield path.parent.resolve() / path.name
                yield path.resolve()


def inspect(command):
    result = subprocess.run(command, capture_output=True, check=True, timeout=30)
    if result.stderr or not result.stdout.strip():
        raise ValueError(f"incomplete inventory from {command[0]}")
    return os.fsdecode(result.stdout)


@lru_cache(maxsize=1)
def process_reader():
    # Load the checkout's exact argv reader even when invoked from another cwd.
    return runpy.run_path(str(Path(__file__).resolve().parents[1] / "dashboard/agent_process.py"))


def processes():
    return process_paths(["-u", str(os.getuid())], ["-U", str(os.getuid())])


def process_paths(lsof_filter, ps_filter):
    listing = inspect(["lsof", "-nP", *lsof_filter, "-F0pfn"])
    cwd = {}
    refs = set()
    pid = field = None
    for item in listing.split("\0"):
        item = item.lstrip("\n")
        if item.startswith("p"):
            pid = item[1:]
        elif item.startswith("f"):
            field = item[1:]
        elif item.startswith("n") and pid:
            if field == "cwd" and item.startswith("n/") and Path(item[1:]).is_dir():
                cwd[pid] = Path(item[1:]).resolve(strict=True)
            if item.startswith("n/"):
                refs.add(Path(item[1:]).resolve())
    if not cwd:
        raise ValueError("missing process working directories")
    reader = process_reader()
    listing = inspect(["ps", *ps_filter, "-o", "pid=,stat="])
    for line in listing.splitlines():
        pid, status = line.split()
        if pid == str(os.getpid()) or status.startswith("Z"):
            continue
        # KERN_PROCARGS2 on Darwin and /proc/PID/cmdline on Linux.
        args = reader["argv"](int(pid))
        if not args:
            try:
                os.kill(int(pid), 0)
            except ProcessLookupError:
                continue
            raise ValueError(f"cannot read argv for PID {pid}")
        raw = reader["cwd"](int(pid))
        directory = Path(raw).resolve(strict=True) if raw else cwd.get(pid)
        if directory is None and re.fullmatch(r"\([^/]+\)", args[0]):
            # A parenthesized process title is not a relative executable.
            args = args[1:]
        refs.update(paths(args, directory, argv=True))
    return refs


def referenced(root, refs):
    return any(path.is_relative_to(root) for path in refs)


def owned(root, roots, mail, original=None):
    original = original or root
    if root.resolve() != root or not root.is_dir() or root.is_mount():
        return False
    if mail:
        if not re.fullmatch("[0-9a-f]{40}", root.name) or set(root.iterdir()) != {root / "venv"}:
            return False
        venv = root / "venv"
        if (venv.resolve() != venv or not (venv / "pyvenv.cfg").is_file()
                or not (venv / "bin/python").is_file()):
            return False
        data = read(venv / ".orrery-venv-origin.json", private=True)
        return (data.get("kind") == "orrery-mail-venv-origin-v1"
                and data.get("managed_checkout_build") is True and data.get("source_id") == root.name)
    receipt = root / ".orrery-managed-install.json"
    data = read(receipt)
    details = data.get("details")
    profiles = root / "profiles"
    return (str(original) in roots and data.get("complete") is True
            and data.get("harness") == original.parent.name and isinstance(details, dict)
            and details.get("managed_root") == str(original)
            and details.get("generation_receipt") == str(original / receipt.name)
            and profiles.is_symlink() and profiles.readlink() == original.parent / "profiles")


def targets(base, state, manual):
    if base.name != "candidates":
        pointer = read(base / "current.json")
        current = pointer["generation"]
        if pointer.get("managed_root") != str(base / current):
            raise ValueError("current root mismatch")
        return current, pointer.get("previous_generation") or manual, pointer

    mail = state["agent_mail"]
    current = Path(mail["candidate_venv"])
    metadata = Path(mail["deployment_metadata"])
    if (current.parent.parent != base or current.name != "venv"
            or current.resolve() != current or not current.is_dir()
            or metadata.parent.parent != base.parent / "renders"
            or mail.get("deployment_identified") is not True):
        raise ValueError("unidentified deployment")
    deployment = read(metadata, private=True)
    update = mail.get("update") or {}
    old = mail.get("previous_candidate_venv") or update.get("previous_candidate_venv")
    if old and (Path(old).parent.parent != base or Path(old).name != "venv"
                or Path(old).resolve() != Path(old) or not Path(old).is_dir()):
        raise ValueError("unexpected previous venv")
    return current.parent.name, Path(old).parent.name if old else manual, deployment


def deployment_matches(metadata, candidate, state, data):
    mail = state["agent_mail"]
    service_env = metadata.with_name("service.env")
    expected = {
        "kind": "orrery-mail-deployment-v1",
        "candidate_venv": str(candidate / "venv"),
        "enroll_bin": str(candidate / "venv/bin/agentstack-enroll"),
        "source_id": candidate.name,
        "state_root": mail["state_root"],
        "mcp_url": state["env"]["AGENTSTACK_MCP_URL"],
        "service_env": str(service_env),
    }
    return (service_env.resolve() == service_env and service_env.is_file()
            and service_env.stat().st_uid == os.getuid() and not service_env.stat().st_mode & 0o077
            and all(value and data.get(key) == value for key, value in expected.items()))


def validate_pair(base, state, manual, roots):
    current, old, record = targets(base, state, manual)
    mail = base.name == "candidates"
    entries = set(base.iterdir())
    if current == old or (manual is not None and manual != old):
        raise ValueError("ambiguous previous generation")
    for name in (current, old):
        if (not name or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name)
                or name == "profiles" or base / name not in entries
                or not owned(base / name, roots, mail)):
            raise ValueError("unverified current or previous generation")
    if mail:
        metadata = Path(state["agent_mail"]["deployment_metadata"])
        if (metadata.name != "deployment.json"
                or state["agent_mail"]["service_env"] != str(metadata.with_name("service.env"))
                or not deployment_matches(metadata, base / current, state, record)):
            raise ValueError("current render mismatch")
        update = state["agent_mail"].get("update") or {}
        previous_env = update.get("previous_service_env")
        for other in metadata.parent.parent.glob("*/deployment.json"):
            if other == metadata or (previous_env and str(other.with_name("service.env")) != previous_env):
                continue
            try:
                if deployment_matches(other, base / old, state, read(other, private=True)):
                    break
            except (ValueError, OSError, RuntimeError):
                continue
        else:
            raise ValueError("previous render not verified")
    return current, old, record


@contextmanager
def directory(path, parent=None):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
    try:
        yield fd
    finally:
        os.close(fd)


def check_identity(path, info):
    if path.resolve() != path or not os.path.samestat(path.lstat(), info):
        raise ValueError(f"directory changed: {path}")


def discard(root, identity, parent_info, roots, mail, verify):
    base = root.parent
    name = ".cleanup-" + secrets.token_hex(16)
    with directory(base) as parent:
        if not os.path.samestat(os.fstat(parent), parent_info):
            raise ValueError("parent changed")
        os.mkdir(name, 0o700, dir_fd=parent)
        with directory(name, parent) as staging:
            stage_info = os.fstat(staging)
            if stage_info.st_uid != os.getuid() or stage_info.st_mode & 0o077:
                raise ValueError("unsafe staging directory")
            check_identity(base, parent_info)
            check_identity(root, identity)
            os.rename(root.name, root.name, src_dir_fd=parent, dst_dir_fd=staging)
            moved = base / name / root.name
            # Leave an unexpected object untouched for manual recovery.
            try:
                check_identity(base, parent_info)
                check_identity(moved.parent, stage_info)
                check_identity(moved, identity)
                verify()
                check_identity(base, parent_info)
                check_identity(moved.parent, stage_info)
                check_identity(moved, identity)
                if not owned(moved, roots, mail, original=root):
                    raise ValueError("ownership changed")
                shutil.rmtree(root.name, dir_fd=staging)
            except Exception as error:
                raise ValueError(f"cleanup interrupted at {moved}: {error}") from error
        os.rmdir(name, dir_fd=parent)


def save(path, state, updated, parent):
    name = ".manifest-" + secrets.token_hex(16)
    fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(updated, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        check_identity(path.parent, os.fstat(parent))
        if read(path) != state:
            raise ValueError("manifest changed before publication")
        os.replace(name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
    finally:
        try:
            os.unlink(name, dir_fd=parent)
        except FileNotFoundError:
            pass


def cleanup(install, apply=False, previous=None):
    if (sys.version_info < (3, 11) or "dir_fd" not in signature(shutil.rmtree).parameters
            or not getattr(shutil.rmtree, "avoids_symlink_attacks", False)):
        raise ValueError("Python 3.11+ with symlink-safe rmtree(dir_fd=...) required")
    with directory(install) as parent:
        fcntl.flock(parent, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run(install, apply, previous, parent)


def run(install, apply, previous, parent):
    manifest = install / "install-state.json"
    state = read(manifest)
    roots = state.get("managed_harness_roots", [])
    if (state.get("install_dir") != str(install) or state.get("tool") != "claude-agent-stack"
            or not isinstance(roots, list)):
        raise ValueError("unsafe installation or platform")
    inventory = processes()
    for kind in ("hermes", "dsh", "mail"):
        mail = kind == "mail"
        base = install / "mail-service/candidates" if mail else install / "harnesses" / kind
        if not base.exists():
            continue
        manual = (previous or {}).get(kind)
        try:
            if base.resolve() != base or (base / "profiles").is_symlink():
                raise ValueError("redirected base or profiles")
            parent_info = base.lstat()
            current, old, record = validate_pair(base, state, manual, roots)
            entries = sorted(base.iterdir())
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError) as error:
            print("skip", kind, error)
            continue
        references = set(paths(({**state, "managed_harness_roots": []}, record), install))
        for root in entries:
            if root.name in (current, old, manual, "profiles", "current.json"):
                continue
            try:
                identity = root.lstat()
                proven = owned(root, roots, mail)
            except (ValueError, OSError, RuntimeError):
                proven = False
            if not proven or referenced(root, references) or referenced(root, inventory):
                print("skip", root)
                continue
            if apply:
                def verify():
                    check_identity(install, os.fstat(parent))
                    if (read(manifest) != state
                            or referenced(root, paths(({**state, "managed_harness_roots": []}, record), install))
                            or validate_pair(base, state, manual, roots) != (current, old, record)):
                        raise ValueError("installation changed, stopping")

                if referenced(root, processes()):
                    raise ValueError("process inventory changed")
                verify()
                discard(root, identity, parent_info, roots, mail, verify)
                if not mail:
                    roots = [name for name in roots if name != str(root)]
                    updated = {**state, "managed_harness_roots": roots}
                    save(manifest, state, updated, parent)
                    state = updated
            print("removed" if apply else "would remove", root)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--install-dir", type=Path, default=Path.home() / ".agentstack")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--dry-run", action="store_true")
    kinds = ("hermes", "dsh", "mail")
    for kind in kinds:
        parser.add_argument("--previous-" + kind, help="verified previous directory name for legacy installs")
    args = parser.parse_args()
    try:
        cleanup(args.install_dir.expanduser().absolute(), args.apply,
                {kind: getattr(args, "previous_" + kind) for kind in kinds})
    except (ValueError, OSError, subprocess.SubprocessError, RuntimeError, KeyError, TypeError) as error:
        parser.exit(1, f"cleanup stopped: {error}\n")


if __name__ == "__main__":
    main()
