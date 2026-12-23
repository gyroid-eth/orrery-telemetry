"""Exact Codex rollout paths and bounded streaming for archived JSONL."""

from contextlib import closing
import functools
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess


PLAIN_SUFFIX = ".jsonl"
ARCHIVE_SUFFIX = ".jsonl.zst"
MAX_HEADER = 256 * 1024
_BLOCK = 128 * 1024
_MAX_LINE = 64 * 1024 * 1024


class ArchiveError(OSError):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def resolve_rollout(path, *, legacy_sessions=None, source_sessions=None):
    """Find just the recorded rollout, preferring its plain representation."""
    path = Path(path)
    if not path.is_absolute() or not path.name.endswith((PLAIN_SUFFIX, ARCHIVE_SUFFIX)):
        return None
    try:
        found = _rollout_at(path)
        if found is not None or legacy_sessions is None:
            return found
        relative = Path(os.path.abspath(path)).relative_to(legacy_sessions)
        root = Path(source_sessions).resolve()
        return _rollout_at(root / relative, root=root)
    except (OSError, RuntimeError, ValueError):
        return None


def resolve_resume_rollout(path, runtime_dir, name):
    legacy = Path(os.path.abspath(runtime_dir)) / "child-agents" / (name + ".codex-home") / "sessions"
    source = Path(os.path.expanduser(os.environ.get("CODEX_HOME") or "~/.codex")) / "sessions"
    return resolve_rollout(path, legacy_sessions=legacy, source_sessions=source)


def _rollout_at(path, *, root=None):
    plain = path.with_name(path.name.removesuffix(".zst"))
    resolved = plain.resolve()
    if resolved.is_file() and (root is None or resolved.is_relative_to(root)):
        # Retain an existing receipt's plain path for compatibility.
        return resolved if root is not None else plain
    archive = plain.parent.resolve() / (plain.name + ".zst")
    if (root is None or archive.is_relative_to(root)) and not archive.is_symlink() and archive.is_file():
        return archive
    return None


def _blocks(stream):
    # read1 hands over what is decoded before an incomplete last frame raises.
    while block := stream.read1(_BLOCK):
        yield block


def _package_blocks(source, context):
    # The package's stream_reader can silently stop on an incomplete frame.
    # Feed small input blocks to the incremental decoder and require frame EOF.
    frame = None
    while data := source.read(1024):
        while data:
            if frame is None:
                frame = context.decompressobj()
            yield frame.decompress(data)
            if frame.eof:
                data = frame.unused_data
                frame = None
            else:
                break
    if frame is not None:
        raise EOFError


def _cli_blocks(source, executable):
    with subprocess.Popen([executable, "-dc", "-M128MB"], stdin=source,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            yield from _blocks(process.stdout)
            if process.wait() != 0:
                raise ArchiveError("compressed_history_invalid")
        finally:
            if process.poll() is None:
                process.kill()


def _decode_archive(source):
    try:
        from compression import zstd
    except (ImportError, OSError):
        zstd = None
    if zstd is not None:
        try:
            with zstd.ZstdFile(source, options={zstd.DecompressionParameter.window_log_max: 27}) as stream:
                yield from _blocks(stream)
        except (OSError, EOFError, zstd.ZstdError) as exc:
            raise ArchiveError("compressed_history_invalid") from exc
        return

    try:
        import zstandard
        context = zstandard.ZstdDecompressor(max_window_size=128 * 1024 * 1024)
        supports_eof = hasattr(context.decompressobj(), "eof")
    except (ImportError, OSError, AttributeError, TypeError):
        supports_eof = False
    if supports_eof:
        try:
            yield from _package_blocks(source, context)
        except (OSError, EOFError, zstandard.ZstdError) as exc:
            raise ArchiveError("compressed_history_invalid") from exc
        return

    executable = shutil.which("zstd")
    if executable is None:
        raise ArchiveError("zstd_unavailable")
    yield from _cli_blocks(source, executable)


def archive_blocks(path):
    """Yield decompressed bytes and require a complete stream on exhaustion."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        with os.fdopen(os.open(path, flags), "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise ArchiveError("compressed_history_invalid")
            yield from _decode_archive(source)
    except ArchiveError:
        raise
    except OSError as exc:
        raise ArchiveError("compressed_history_invalid") from exc


def archive_lines(path, expected_session_id):
    """Yield JSONL records in order without retaining decompressed history."""
    try:
        signature = _signature(path)
        with closing(_archive_lines(path)) as lines:
            session_id, _cwd = _read_header(next(lines, b""))
            if session_id != expected_session_id:
                raise ArchiveError("id_mismatch")
            yield from lines
        if _signature(path) != signature:
            raise ArchiveError("compressed_history_invalid")
    except ArchiveError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise ArchiveError("compressed_history_invalid") from exc


def _archive_lines(path):
    pending = bytearray()
    with closing(archive_blocks(path)) as blocks:
        for block in blocks:
            parts = block.split(b"\n")
            pending.extend(parts[0])
            if len(pending) > _MAX_LINE:
                raise ArchiveError("compressed_history_invalid")
            if len(parts) > 1:
                yield bytes(pending)
                yield from parts[1:-1]
                pending = bytearray(parts[-1])
    if pending:
        yield bytes(pending)


def _signature(path):
    info = os.stat(path, follow_symlinks=False)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@functools.lru_cache(maxsize=2048)
def _archive_metadata(path, signature):
    # Verify to EOF once per file version so truncation after the header also
    # blocks resume. Only the bounded header is retained during this pass.
    first = bytearray()
    header_done = False
    with closing(archive_blocks(path)) as blocks:
        for block in blocks:
            if not header_done:
                line, separator, _ = block.partition(b"\n")
                first.extend(line)
                if len(first) > MAX_HEADER:
                    raise ArchiveError("compressed_history_invalid")
                header_done = bool(separator)
    if _signature(path) != signature:
        raise ArchiveError("compressed_history_invalid")
    return _read_header(first)


def _read_header(line):
    if len(line) > MAX_HEADER:
        raise ArchiveError("compressed_history_invalid")
    envelope = json.loads(line)
    if isinstance(envelope, dict) and envelope.get("type") == "session_meta":
        payload = envelope.get("payload")
        if isinstance(payload, dict):
            session_id = payload.get("id")
            cwd = payload.get("cwd")
            if isinstance(session_id, str) and session_id:
                return session_id, cwd if isinstance(cwd, str) else None
    raise ArchiveError("compressed_history_invalid")


def archive_metadata(path):
    try:
        return _archive_metadata(os.fspath(path), _signature(path))
    except ArchiveError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise ArchiveError("compressed_history_invalid") from exc
