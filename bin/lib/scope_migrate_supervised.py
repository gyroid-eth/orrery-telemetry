"""Lifecycle boundary for writer authorities explicitly owned by a fixture."""

from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
import time
from typing import Callable, Iterator

from agentstack_mail.namespace_state_io import atomic_json


@dataclass(frozen=True)
class SupervisedWriter:
    """Operations for one fixture launch, including its health and identity proof."""

    pid: Callable[[], int | None]
    health: Callable[[], None]
    stop: Callable[[], None]
    # Return the PID this call launched, or None when it cannot prove a fresh launch.
    # Cutover controllers publish their private PID receipt before accepting writes.
    start: Callable[[], int | None]
    pidfile: Path | None = None
    runner: Path | None = None
    launch_files: tuple[Path, ...] = ()
    # Exact paths configured for this Mail controller. Defaults match mailctl's
    # fixture launch. Neither value is inferred from the observed process.
    mail_python: Path | None = None
    mail_log: Path | None = None


class WriterRecoveryError(RuntimeError):
    pass


@contextmanager
def pause_supervised_writers(
    journal: Path, writers: dict[str, SupervisedWriter], order: tuple[str, ...], source_digest: str,
    *, expected_pids: dict[str, int] | None = None, verify: Callable[[str], None] | None = None,
    bindings: dict[str, dict] | None = None, restore: Callable[[dict], bool] | None = None,
) -> Iterator[dict]:
    """Stop in dependency order and restore unless ownership has moved."""
    before = {}
    for name in order:
        writer = writers[name]
        writer.health()
        pid = writer.pid()
        if type(pid) is not int or pid <= 1:
            raise WriterRecoveryError(f"Cannot identify fixture writer: {name}")
        if expected_pids is not None and pid != expected_pids[name]:
            raise WriterRecoveryError(f"Fixture writer changed since planning: {name}")
        before[name] = {"original_pid": pid, "stop_requested": False, "stopped": False}
    if len({record["original_pid"] for record in before.values()}) != len(before):
        raise WriterRecoveryError("Fixture writer authorities must have distinct process IDs")
    if verify is not None:
        for name in order:
            verify(name)
    state = {
        "schema_version": 2 if bindings is not None else 1,
        "phase": "prepared", "source_digest": source_digest,
        "writers": before,
    }
    if bindings is not None:
        state["bindings"] = bindings
    atomic_json(journal, state)
    started = time.monotonic()
    failure = None
    try:
        for name in order:
            writer = writers[name]
            if writer.pid() != before[name]["original_pid"]:
                raise WriterRecoveryError(f"Fixture writer changed before stop: {name}")
            if verify is not None:
                verify(name)
            state["phase"] = "stopping"
            before[name]["stop_requested"] = True
            atomic_json(journal, state)
            writer.stop()
            if writer.pid() is not None:
                raise WriterRecoveryError(f"Fixture writer is still running: {name}")
            before[name]["stopped"] = True
            atomic_json(journal, state)
        state["phase"] = "stopped"
        atomic_json(journal, state)
        yield state
        for name in order:
            if writers[name].pid() is not None:
                raise WriterRecoveryError(f"Fixture writer restarted while paused: {name}")
    except BaseException as exc:
        failure = type(exc).__name__
        raise
    finally:
        restored = True
        try:
            if restore is not None:
                restored = restore(state)
            else:
                for name in reversed(order):
                    writer = writers[name]
                    if writer.pid() is None:
                        writer.start()
                    writer.health()
                    pid = writer.pid()
                    if type(pid) is not int or pid <= 1:
                        raise WriterRecoveryError(f"Cannot verify restored fixture writer: {name}")
                    before[name]["restored_pid"] = pid
        except BaseException as exc:
            if restore is None:
                state["phase"] = "restore_failed"
            state.update(failure=failure, recovery_failure=type(exc).__name__)
            atomic_json(journal, state)
            raise WriterRecoveryError(f"Failed to restore fixture writers: {exc}") from exc
        else:
            if restored:
                state["phase"] = "restored"
            state.update(failure=failure, elapsed_seconds=time.monotonic() - started)
            atomic_json(journal, state)
