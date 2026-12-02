"""Copy validated signals and preserve proven consumption across directory copies."""

from pathlib import Path
import sqlite3
import stat
from typing import NamedTuple

from agentstack_mail.namespace_state_io import StateMigrationError, atomic_json, connection, tree_manifest
from agentstack_mail.namespace_transform import read_source_signal_envelopes

from .scope_migrate_data import DELIVERY_TABLE, ScopeReceipt


class SignalTree(NamedTuple):
    files: dict
    directories: dict[Path, tuple[int, int, int]]

    def directory_manifest(self) -> dict[str, list[int]]:
        return {path.as_posix(): [device, inode]
                for path, (device, inode, _) in self.directories.items()}


def _directory_stamps(root: Path) -> dict[Path, tuple[int, int, int]]:
    directories = {}
    pending = [root]
    while pending:
        path = pending.pop()
        metadata = path.lstat()
        if stat.S_ISDIR(metadata.st_mode):
            directories[path.relative_to(root)] = (metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns)
            pending.extend(path.iterdir())
    return directories


def signal_tree(root: Path) -> SignalTree:
    # The file manifest does not record empty directories, which are needed
    # to prove an already-consumed signal is absent in the same directory.
    directories = _directory_stamps(root)
    files = tree_manifest(root)
    if directories != _directory_stamps(root):
        raise StateMigrationError("SIGNAL_DIRECTORIES_CHANGED")
    return SignalTree(files, directories)


def _generation(tree: SignalTree, agents: Path, name: str) -> str | None:
    # Same device/inode format as the bridge's signal scan.
    parent = tree.directories.get(agents)
    if parent is None:
        return None
    generation = f"{parent[0]}:{parent[1]}"
    message_dir = tree.directories.get(agents / name)
    if message_dir is not None:
        generation += f"/{message_dir[0]}:{message_dir[1]}"
    return generation


def _leased_generations(delivery: Path) -> list[sqlite3.Row]:
    with connection(delivery) as database:
        if not any(row["name"] == "signal_generation" for row in database.execute(f"PRAGMA table_info({DELIVERY_TABLE})")):
            return []
        return database.execute(
            f"SELECT project_key,agent_name,message_id,signal_generation FROM {DELIVERY_TABLE} "
            "WHERE status='leased' AND signal_generation IS NOT NULL"
        ).fetchall()


def has_generation_bound_leases(delivery: Path) -> bool:
    return bool(_leased_generations(delivery))


def _rebind(delivery: Path, changes: list[tuple]) -> None:
    if changes:
        if any(change[0] is None for change in changes):
            raise StateMigrationError("SIGNAL_DESTINATION_CHANGED")
        with connection(delivery, write=True) as database:
            updated = database.executemany(
                f"UPDATE {DELIVERY_TABLE} SET signal_generation=? "
                "WHERE project_key=? AND agent_name=? AND message_id=? AND status='leased' AND signal_generation=?",
                changes,
            )
            if updated.rowcount != len(changes):
                raise StateMigrationError("SIGNAL_LEASE_CHANGED")


def _safe_component(name: str) -> str:
    if not name or name in {".", ".."} or Path(name).name != name or "\\" in name or "\x00" in name:
        raise StateMigrationError("SIGNAL_DESTINATION_INVALID")
    return name


def stage_pending_signals(
    source_mail: Path, source_delivery: Path, source: Path,
    migrated_mail: Path, migrated_delivery: Path, receipt: ScopeReceipt, destination: Path,
) -> None:
    before = signal_tree(source)
    with connection(migrated_mail) as database:
        slug, project_key = database.execute(
            "SELECT slug,human_key FROM projects WHERE id=?", (receipt.project_id,),
        ).fetchone()
        names = {str(row[0]): row[1] for row in database.execute("SELECT id,name FROM agents")}
    envelopes = read_source_signal_envelopes(source_mail, source, {
        "names": names,
        "instance_id": receipt.mail_instance_id,
    })
    if envelopes.keys() != before.files.keys():
        raise StateMigrationError("SIGNAL_SOURCE_OR_COUNT_CHANGED")

    destination.mkdir(mode=0o700)
    agents = Path("projects") / _safe_component(slug) / "agents"
    expected = set()
    for relative, entry in envelopes.items():
        signal = entry["payload"]
        name = _safe_component(names[str(signal["agent_id"])])
        if len(Path(relative).parts) == 5:
            target = agents / name / f'{signal["message_id"]}.signal'
        else:
            target = agents / f"{name}.signal"
        if target in expected:
            raise StateMigrationError("SIGNAL_DESTINATION_COLLISION")
        expected.add(target)
        payload = {"timestamp": signal["timestamp"], "project": slug, "agent": name}
        if signal["message"] is not None:
            payload["message"] = {
                key: value for key, value in signal["message"].items() if key != "sender_id"
            }
        atomic_json(destination / target, payload)

    # Rebind only consumed leases witnessed in the original physical tree.
    # A missing signal without a matching generation and read receipt is ambiguous.
    leased = _leased_generations(source_delivery)
    preserved = []
    if leased:
        with connection(source_mail) as database:
            slugs = {key: value for value, human_key in database.execute("SELECT slug,human_key FROM projects")
                     for key in (value, human_key)}
            read = {tuple(row) for row in database.execute(
                "SELECT agent_id,message_id FROM message_recipients WHERE read_ts IS NOT NULL"
            )}
        present = {(entry["payload"]["agent_id"], entry["payload"]["message_id"]) for entry in envelopes.values()}
        for old_project, old_name, message_id, old_generation in leased:
            _, agent_id, _ = receipt.delivery_ids[old_project, old_name, message_id]
            if (agent_id, message_id) not in read or (agent_id, message_id) in present:
                continue
            old_agents = Path("projects") / _safe_component(slugs[old_project]) / "agents"
            if _generation(before, old_agents, _safe_component(old_name)) != old_generation:
                continue
            name = _safe_component(names[str(agent_id)])
            directory = agents / name if old_agents / old_name in before.directories else agents
            (destination / directory).mkdir(parents=True, exist_ok=True, mode=0o700)
            preserved.append((name, message_id, old_generation))

    copied = signal_tree(destination)
    if signal_tree(source) != before or set(copied.files) != {path.as_posix() for path in expected}:
        raise StateMigrationError("SIGNAL_SOURCE_OR_COUNT_CHANGED")
    _rebind(migrated_delivery, [
        (_generation(copied, agents, name), project_key, name, message_id, old_generation)
        for name, message_id, old_generation in preserved
    ])


def rebind_copied_signals(mail: Path, delivery: Path, source: SignalTree, copied: SignalTree) -> None:
    leased = _leased_generations(delivery)
    if not leased:
        return
    with connection(mail) as database:
        slug, project_key = database.execute("SELECT slug,human_key FROM projects").fetchone()
    agents = Path("projects") / _safe_component(slug) / "agents"
    _rebind(delivery, [
        (_generation(copied, agents, name), project, name, message_id, old_generation)
        for project, name, message_id, old_generation in leased
        if project == project_key and _generation(source, agents, _safe_component(name)) == old_generation
    ])
