"""Offline cleanup of installer-owned generations. Stop launches and updates first."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


def read(path):
    if path.resolve() != path or not path.is_file():
        raise ValueError(f"unsafe or missing record {path}")
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise ValueError(f"invalid record {path}")
    return data


def processes():
    # Scripts may appear only in argv, mapped files and cwd only in lsof.
    output = []
    for command in (["ps", "-axww", "-o", "command="],
                    ["lsof", "-nP", "-u", str(os.getuid()), "-Fn"]):
        result = subprocess.run(command, capture_output=True, check=True, timeout=30)
        if result.stderr or not result.stdout.strip():
            raise ValueError(f"incomplete inventory from {command[0]}")
        output.append(result.stdout)
    return b"\n".join(output)


def owned(root, roots, mail):
    if root.resolve() != root or not root.is_dir() or root.is_mount():
        return False
    if mail:
        if not re.fullmatch("[0-9a-f]{40}", root.name) or set(root.iterdir()) != {root / "venv"}:
            return False
        data = read(root / "venv/.orrery-venv-origin.json")
        return (data.get("kind") == "orrery-mail-venv-origin-v1"
                and data.get("managed_checkout_build") is True and data.get("source_id") == root.name)
    receipt = root / ".orrery-managed-install.json"
    data = read(receipt)
    details = data.get("details")
    profiles = root / "profiles"
    return (str(root) in roots and data.get("complete") is True
            and data.get("harness") == root.parent.name and isinstance(details, dict)
            and details.get("managed_root") == str(root)
            and details.get("generation_receipt") == str(receipt)
            and profiles.is_symlink() and profiles.readlink() == root.parent / "profiles")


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
    deployment = read(metadata)
    if (deployment.get("kind") != "orrery-mail-deployment-v1"
            or deployment.get("candidate_venv") != str(current)
            or deployment.get("source_id") != current.parent.name):
        raise ValueError("deployment mismatch")
    update = mail.get("update") or {}
    old = mail.get("previous_candidate_venv") or update.get("previous_candidate_venv")
    if old and (Path(old).parent.parent != base or Path(old).name != "venv"
                or Path(old).resolve() != Path(old) or not Path(old).is_dir()):
        raise ValueError("unexpected previous venv")
    return current.parent.name, Path(old).parent.name if old else manual, deployment


def save(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as stream:
        try:
            json.dump(state, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)


def cleanup(install, apply=False, previous=None):
    manifest = install / "install-state.json"
    state = read(manifest)
    roots = state.get("managed_harness_roots", [])
    if (state.get("install_dir") != str(install) or state.get("tool") != "claude-agent-stack"
            or not isinstance(roots, list) or not shutil.rmtree.avoids_symlink_attacks):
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
            current, old, record = targets(base, state, manual)
            if current == old or not all(
                    name and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", name)
                    and name != "profiles" and (base / name).is_dir()
                    and not (base / name).is_symlink() for name in (current, old)):
                raise ValueError("current or distinct previous generation unknown")
            entries = sorted(base.iterdir())
            if base / current not in entries or base / old not in entries:
                raise ValueError("generation spelling mismatch")
            if mail and any((base / name / "venv").is_symlink() for name in (current, old)):
                raise ValueError("redirected venv")
        except (ValueError, OSError, KeyError, TypeError, RuntimeError, AttributeError) as error:
            print("skip", kind, error)
            continue
        references = json.dumps(({**state, "managed_harness_roots": []}, record), ensure_ascii=False)
        for root in entries:
            if root.name in (current, old, manual, "profiles", "current.json"):
                continue
            try:
                proven = owned(root, roots, mail)
            except (ValueError, OSError, RuntimeError):
                proven = False
            if not proven or json.dumps(str(root), ensure_ascii=False)[1:-1] in references or os.fsencode(root) in inventory:
                print("skip", root)
                continue
            if apply:
                if (os.fsencode(root) in processes() or read(manifest) != state
                        or targets(base, state, manual) != (current, old, record)
                        or not owned(root, roots, mail)):
                    raise ValueError("process or installation changed, stopping")
                shutil.rmtree(root)
                if not mail:
                    roots[:] = [name for name in roots if name != str(root)]
                    save(manifest, state)
            print("removed" if apply else "would remove", root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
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
