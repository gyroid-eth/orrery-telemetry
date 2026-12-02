"""Opt-in native context evidence for a locally declared safe checkpoint."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import subprocess
import tempfile
import time


HEADER = "X-Orrery-Context-Rotation"
VERSION = 1
CHECKPOINT_MAX_AGE = 15
CONTEXT_MAX_AGE = 120
MAX_RESERVATIONS = 512
SOURCES = {"claude": "claude_statusline", "codex": "codex_rollout"}
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")


def _recent(value, now, age):
    return type(value) in (int, float) and now - age <= value <= now + 1


def _identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def _generation(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


def _owned_directory(directory, *, private):
    try:
        info = directory.lstat()
        prohibited = 0o077 if private else 0o022
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) & prohibited == 0)
    except (OSError, AttributeError):
        return False


def _physical_runtime(runtime):
    try:
        return (runtime.is_absolute() and runtime.resolve(strict=True) == runtime
                and _owned_directory(runtime, private=False))
    except (OSError, RuntimeError, ValueError):
        return False


def _transcript_identity(path):
    if not isinstance(path, str) or not os.path.isabs(path):
        return None
    try:
        info = os.stat(path, follow_symlinks=False)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def _checkpoint_directory(runtime):
    return Path(runtime) / "context-rotation-checkpoints"


def _git_snapshot(workdir):
    if workdir is None or not workdir.is_absolute():
        return None
    env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        result = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "status", "--porcelain=v2", "--branch", "--no-ahead-behind", "--no-renames",
             "--untracked-files=normal", "--ignore-submodules=none", "-z"],
            cwd=workdir, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=True, timeout=3,
        )
        directory = workdir.resolve(strict=True)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return None
    snapshot = {"working_directory": str(directory), "has_uncommitted_changes": False}
    head_seen = False
    for line in result.stdout.split(b"\0"):
        if line.startswith(b"# branch.oid "):
            head = os.fsdecode(line[len(b"# branch.oid "):])
            if SHA.fullmatch(head):
                snapshot["head"] = head
                head_seen = True
            elif head == "(initial)":
                head_seen = True
        elif line.startswith(b"# branch.head "):
            branch = os.fsdecode(line[len(b"# branch.head "):])
            if branch != "(detached)":
                snapshot["branch"] = branch
        elif line and not line.startswith(b"# "):
            snapshot["has_uncommitted_changes"] = True
    return snapshot if head_seen else None


def write_checkpoint(runtime, *, instance, agent_id, generation, session_id, assignment,
                     transcript, workdir=None, clock=time.time):
    """Record an operator's explicit affirmation, bound to the unchanged transcript."""
    runtime = Path(runtime)
    if (not _physical_runtime(runtime)
            or not all(map(_identifier, (instance, session_id, assignment)))
            or type(agent_id) is not int or not 0 < agent_id < 2**63 or not _generation(generation)):
        raise ValueError("invalid runtime or checkpoint identity")
    transcript = os.fspath(transcript)
    identity = _transcript_identity(transcript)
    if identity is None:
        raise ValueError("checkpoint requires a current regular transcript")
    git = _git_snapshot(Path(workdir)) if workdir is not None else None
    if _transcript_identity(transcript) != identity:
        raise ValueError("transcript changed while recording the checkpoint")
    record = {
        "version": VERSION, "mail_instance_id": instance, "mail_agent_id": agent_id,
        "generation": generation, "session_id": session_id, "assignment_id": assignment,
        "assignment_state": "unfinished", "checkpoint_safe": True, "has_children": False,
        "checkpoint_at": clock(), "transcript_identity": identity,
    }
    if git is not None:
        record["git"] = git
    directory = _checkpoint_directory(runtime)
    directory.mkdir(mode=0o700, exist_ok=True)
    if not _owned_directory(directory, private=True):
        raise ValueError("checkpoint directory must be owner-only")
    path = directory / f"{agent_id}.json"
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as out:
            temporary = Path(out.name)
            json.dump(record, out, ensure_ascii=True)
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return path


def _expiry(value):
    # The current storage uses integer UTC microseconds. Earlier databases
    # store UTC as ISO text. Reject unrecognized storage types.
    if type(value) is int and value > 10**12:
        return value / 1_000_000
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _mail_snapshot(open_mail, project, name, parent, agent_id, instance, now_fn):
    """Verify the current owner and read its reservations in one Mail snapshot."""
    try:
        with open_mail() as db:
            if not db.in_transaction:
                db.execute("BEGIN")
            identity = db.execute("SELECT instance_id FROM mail_instances WHERE id = 1").fetchone()
            if not identity or identity[0] != instance:
                return False, None
            owners = dict(db.execute(
                "SELECT a.name, a.id FROM agents a JOIN projects p ON a.project_id = p.id "
                "WHERE p.human_key = ? AND a.name IN (?, ?) AND a.retired_at IS NULL",
                (project, name, parent),
            ))
            if owners.get(name) != agent_id or parent not in owners:
                return False, None
            try:
                leases = db.execute(
                    "SELECT path_pattern, expires_ts FROM file_reservations "
                    "WHERE agent_id = ? AND project_id = (SELECT id FROM projects WHERE human_key = ?) "
                    "AND released_ts IS NULL ORDER BY id LIMIT ?",
                    (agent_id, project, MAX_RESERVATIONS + 1),
                ).fetchall()
            except sqlite3.Error:
                return True, None
    except sqlite3.Error:
        return False, None
    if len(leases) > MAX_RESERVATIONS:
        return True, None
    now = now_fn()
    expiries = {}
    for path, expiry in leases:
        expires = _expiry(expiry)
        if expires is None:
            return True, None
        if expires > now:
            if not isinstance(path, str) or not os.path.isabs(path) or "\0" in path:
                return True, None
            expiries[path] = max(expiries.get(path, expires), expires)
    return True, expiries


def _at_delivery(row, expiries, now, *, pane_current):
    evidence = row["context_rotation_evidence"]
    if (not pane_current or not _recent(evidence["checkpoint_at"], now, CHECKPOINT_MAX_AGE)
            or not _recent(evidence["context"]["observed_at"], now, CONTEXT_MAX_AGE)):
        return {key: value for key, value in row.items() if key != "context_rotation_evidence"}
    if expiries:
        paths = [path for path, expires in expiries.items() if expires > now]
        if len(paths) != len(expiries):
            return {**row, "context_rotation_evidence": {**evidence, "reservation_paths": paths}}
    return row


class Evidence:
    """Build a response-local envelope without publishing internal paths or credentials."""

    def __init__(self, runtime, *, open_mail, read_private, read_claude, read_launches, read_panes, clock=time.time):
        self.directory = _checkpoint_directory(runtime)
        self.open_mail = open_mail
        self.read_private = read_private
        self.read_claude = read_claude
        self.read_launches = read_launches
        self.read_panes = read_panes
        self.clock = clock
        self.pending = {}

    def _directory_is_private(self):
        return (_physical_runtime(self.directory.parent)
                and _owned_directory(self.directory, private=True))

    def checkpoint(self, row, registration, state, live_parent, resident, kind, provenance):
        generation = row.get("session_action_revision")
        if (not registration or not state or state.get("launch_origin") != "child" or not _generation(generation)
                or not live_parent or live_parent != state.get("parent_agent") or live_parent == row.get("name")
                or resident or state.get("retired_at") or state.get("resume_in_progress_at")
                or state.get("codex_standalone") is True
                or row.get("running") is not True or row.get("category") != "agent"
                or row.get("surface") != "tmux" or row.get("mail_linked") is not True
                or row.get("lifecycle") == "persistent" or row.get("parentless") is True
                or row.get("act_state") != "wait" or row.get("provider_stall") or row.get("reader_phase")
                or row.get("history_binding") != "bound" or not _identifier(row.get("history_session_id"))
                or (kind == "claude" and not row.get("history_receipt_ts"))
                or kind not in SOURCES or (kind == "codex" and provenance.get("launch_origin") != "child")
                or not self._directory_is_private()):
            return None
        agent_id = registration.get("agent_id")
        if type(agent_id) is not int or not 0 < agent_id < 2**63:
            return None
        checkpoint = self.read_private(self.directory / f"{agent_id}.json", limit=8192)
        now = self.clock()
        if (type(checkpoint.get("version")) is not int or checkpoint["version"] != VERSION
                or not _identifier(checkpoint.get("mail_instance_id"))
                or type(checkpoint.get("mail_agent_id")) is not int or checkpoint["mail_agent_id"] != agent_id
                or checkpoint.get("generation") != generation or checkpoint.get("session_id") != row["history_session_id"]
                or not _identifier(checkpoint.get("assignment_id")) or checkpoint.get("assignment_state") != "unfinished"
                or checkpoint.get("checkpoint_safe") is not True or checkpoint.get("has_children") is not False
                or not _recent(checkpoint.get("checkpoint_at"), now, CHECKPOINT_MAX_AGE)):
            return None
        return checkpoint

    def record(self, row, registration, parent, kind, checkpoint, fields):
        observed_at = fields.pop("_context_observed_at", None)
        if observed_at is not None:
            self.pending[row["name"]] = (registration, parent, kind, checkpoint, observed_at, dict(fields))

    def attach(self, rows):
        parents = {row.get("parent_agent") for row in rows if row.get("parent_state") == "child"
                   and row.get("category") != "retired"}
        candidates = [row for row in rows if row["name"] in self.pending and row["name"] not in parents]
        if not candidates:
            return
        launches = self.read_launches(candidates)
        for row in candidates:
            launch = launches.get(row["name"])
            if launch is not None and launch[0] == row["session_action_revision"]:
                snapshot = self._envelope(row, *self.pending[row["name"]])
                if snapshot is not None:
                    evidence, _ = snapshot
                    row["context_rotation_evidence"] = evidence

    def current_rows(self, rows, roster_at):
        """Revalidate cached evidence or request a rebuild by returning None."""
        candidates = [row for row in rows if "context_rotation_evidence" in row]
        if not candidates:
            return rows
        for row in candidates:
            _, _, kind, checkpoint, observed_at, fields = self.pending[row["name"]]
            if (not _recent(roster_at, self.clock(), CHECKPOINT_MAX_AGE)
                    or not self._directory_is_private()
                    or self.read_private(self.directory / f"{checkpoint['mail_agent_id']}.json", limit=8192) != checkpoint):
                return None
            if kind == "claude":
                # Statusline writes can replace the native sample without touching the transcript.
                native = self.read_claude(self.directory.parent, checkpoint["session_id"],
                                          row.get("transcript_path"), row.get("created"),
                                          now=self.clock(), include_observed_at=True)
                if native != {**fields, "_context_observed_at": observed_at}:
                    return None

        launches = self.read_launches(candidates)
        expiries_by_agent = {}
        for row in candidates:
            name = row["name"]
            evidence = row["context_rotation_evidence"]
            launch = launches.get(name)
            if launch is None or launch[0] != evidence["generation"]:
                return None
            snapshot = self._envelope(row, *self.pending[name])
            if snapshot is None or snapshot[0] != evidence:
                return None
            expiries_by_agent[name] = snapshot[1]

        # Mail reads can overlap a pane switch or an earlier row's expiry.
        # Read active panes once, then project the result without changing the cache.
        panes = self.read_panes(expiries_by_agent.keys())
        now = self.clock()
        if not _recent(roster_at, now, CHECKPOINT_MAX_AGE):
            return None
        projected = []
        for row in rows:
            name = row["name"]
            if name in expiries_by_agent:
                row = _at_delivery(row, expiries_by_agent[name], now,
                                   pane_current=panes.get(name) == launches[name][1])
            projected.append(row)
        return projected

    def _envelope(self, row, registration, parent, kind, checkpoint, observed_at, fields):
        created = row.get("created")
        checked_at = checkpoint["checkpoint_at"]
        used = fields["ctx_used"]
        current_transcript = _transcript_identity(row.get("transcript_path"))
        instance = checkpoint["mail_instance_id"]
        agent_id = registration["agent_id"]
        if (row.get("parent_state") != "child" or row.get("parent_agent") != parent
                or row.get("harness_kind") != kind or row.get("mail_status") == "unavailable"
                or row.get("mail_instance_id", instance) != instance or row.get("mail_agent_id", agent_id) != agent_id
                or row.get("retired_but_alive") or row.get("retired") or row.get("act_state") != "wait"
                or row.get("ctx_used") != used
                or type(created) not in (int, float) or not 0 < created <= min(observed_at, checked_at)
                or current_transcript is None or current_transcript != checkpoint.get("transcript_identity")):
            return None
        owned, expiries = _mail_snapshot(self.open_mail, registration["project_key"], row["name"],
                                         parent, agent_id, instance, self.clock)
        now = self.clock()
        if (not owned or not _recent(checked_at, now, CHECKPOINT_MAX_AGE)
                or not _recent(observed_at, now, CONTEXT_MAX_AGE)):
            return None
        evidence = {
            key: checkpoint[key] for key in ("mail_instance_id", "mail_agent_id", "generation", "assignment_id",
                                              "assignment_state", "checkpoint_safe", "checkpoint_at", "has_children")
        }
        evidence["managed_ephemeral_child"] = True
        evidence["context"] = {"source": SOURCES[kind], "observed_at": observed_at, "used_percent": used,
                               "session_id": checkpoint["session_id"], "generation": checkpoint["generation"]}
        if expiries is not None:
            evidence["reservation_paths"] = list(expiries)
        git = checkpoint.get("git")
        cwd = row.get("cwd")
        if isinstance(git, dict) and isinstance(cwd, str) and os.path.isabs(cwd):
            if git.get("working_directory") == os.path.realpath(cwd):
                result = {}
                head = git.get("head")
                if isinstance(head, str) and SHA.fullmatch(head):
                    result["head"] = head
                branch = git.get("branch")
                if isinstance(branch, str) and re.fullmatch(r"[^\x00-\x20\x7f\ud800-\udfff]{1,1024}", branch):
                    result["branch"] = branch
                if type(git.get("has_uncommitted_changes")) is bool:
                    result["has_uncommitted_changes"] = git["has_uncommitted_changes"]
                if result:
                    evidence["git"] = result
        return evidence, expiries


def main():
    parser = argparse.ArgumentParser(description="Record a local context rotation checkpoint for a managed child.")
    parser.add_argument("--runtime-dir", required=True, type=Path)
    parser.add_argument("--mail-instance-id", required=True)
    parser.add_argument("--mail-agent-id", required=True, type=int)
    parser.add_argument("--generation", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--assignment-id", required=True)
    parser.add_argument("--transcript", required=True, type=Path)
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--confirm-safe-unfinished-leaf", required=True, action="store_true")
    args = parser.parse_args()
    try:
        write_checkpoint(args.runtime_dir, instance=args.mail_instance_id, agent_id=args.mail_agent_id,
                         generation=args.generation, session_id=args.session_id, assignment=args.assignment_id,
                         transcript=args.transcript, workdir=args.workdir)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
