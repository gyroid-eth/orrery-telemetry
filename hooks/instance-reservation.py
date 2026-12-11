"""Resolve in-place scope guards and carry checked leases from Pre to Post."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import tempfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin/lib"))
from instance_scope import PUBLIC_INSTANCE_KEY, read_scope
from protected_roots import normalize_folder, physical_spelling, protected_path_match, read_ledger
from reservation_paths import instance_path_key


def _text(value):
    if not isinstance(value, str) or any(char in value for char in "\x00\r\n\t"):
        raise ValueError("invalid hook field")
    return value


def _lease_ids(value):
    if (not isinstance(value, list) or not value
            or any(type(lease) is not int or lease <= 0 for lease in value)):
        raise ValueError("invalid reservation receipt")
    return value


def verify_mail_scope(opener, url, headers, instance):
    message = {"jsonrpc": "2.0", "id": "reservation-scope", "method": "tools/call",
               "params": {"name": "health_check", "arguments": {}}}
    request = urllib.request.Request(url, data=json.dumps(message).encode(), headers=headers)
    with opener.open(request, timeout=3) as response:
        result = json.load(response)["result"]
    health = result["structuredContent"]
    if (result.get("isError") or health.get("status") != "ok"
            or health.get("capabilities", {}).get("single_scope_v1") is not True
            or health.get("scope_mode") != "instance" or health.get("server_instance_id") != instance):
        raise ValueError("Mail does not match the active instance scope")


def write_receipt(path, *, agent, key, project, instance, leases):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("unsafe reservation receipt directory")
    debounce = path.parent.parent / "file_release_debounce"
    (debounce / debounce_key(agent, key)).unlink(missing_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(dict(agent=agent, key=key, project=project, instance=instance,
                           leases=_lease_ids(leases)), stream)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def debounce_key(agent, path):
    return hashlib.sha1((agent + "\x00" + instance_path_key(path)).encode("utf-8")).hexdigest()


def _read_receipt(path):
    if not path.parent.is_dir():
        return None
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise ValueError("unsafe reservation receipt directory")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("unsafe reservation receipt")
        return json.loads(stream.read(65537))


def main():
    phase, install, runtime, live_key = sys.argv[1:]
    scope = read_scope(install)
    if scope is None:
        return 125
    payload = json.load(sys.stdin)
    session = _text(payload.get("session_id", ""))
    operation = _text(payload.get("tool_name", ""))
    inputs = payload.get("tool_input", {})
    requested = _text(inputs.get("file_path", inputs.get("path", "")))
    if not requested:
        return 1
    cwd = _text(payload.get("cwd") or os.getcwd())
    if not Path(cwd).is_absolute():
        raise ValueError("hook cwd must be absolute")
    identity = _text(payload.get("tool_use_id") or payload.get("call_id") or "")
    raw = _text(payload.get("reservation_target", inputs.get("path", requested)))
    reference = json.dumps([session, operation, cwd, raw, identity], ensure_ascii=False)
    receipt = Path(runtime) / "instance-edit-receipts" / hashlib.sha256(reference.encode()).hexdigest()
    if phase == "post":
        saved = _read_receipt(receipt)
        if saved is None:
            return 1
        if saved["instance"] != scope.mail_instance_id or saved["project"] not in scope.internal_keys:
            raise ValueError("reservation receipt belongs to another Mail connection")
        fields = (session, instance_path_key(saved["key"]), saved["project"], PUBLIC_INSTANCE_KEY,
                  scope.mail_instance_id, str(receipt), saved["agent"], json.dumps(_lease_ids(saved["leases"])))
    else:
        try:
            ledger = read_ledger(Path(install) / "protected-roots.json")
            if ledger["state"] != "active":
                raise ValueError("ledger is not active")
        except (OSError, ValueError) as exc:
            raise ValueError("PROTECTED_ROOTS_STATE_INVALID: cannot read the active ledger") from exc
        if not ledger["roots"]:
            return 1
        if re.match(r"^[A-Za-z]:[\\/]", requested):
            target = PureWindowsPath(requested)
        else:
            target = Path(cwd) / Path(requested).expanduser()
        if operation in {"Delete", "MoveSource"}:
            parent = Path(normalize_folder(str(target.parent), must_exist=False, check_only=True))
            if (parent / target.name).is_symlink():
                _, parent_key = protected_path_match(parent, ledger["roots"])
                key = str(physical_spelling(Path(parent_key), (target.name,))) if parent_key else None
            else:
                absolute = normalize_folder(str(parent / target.name), must_exist=False, check_only=True)
                _, key = protected_path_match(Path(absolute), ledger["roots"])
        else:
            absolute = normalize_folder(str(target), must_exist=False, check_only=True)
            _, key = protected_path_match(Path(absolute), ledger["roots"])
        if key is None:
            return 1
        project = live_key or scope.canonical_project_key
        if project not in scope.internal_keys or not session:
            raise ValueError("unknown project or missing session for the protected edit")
        fields = (session, instance_path_key(key), project, PUBLIC_INSTANCE_KEY, scope.mail_instance_id,
                  str(receipt), "-", "[]")
    print("\t".join(_text(value) for value in fields))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, TypeError, AttributeError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
