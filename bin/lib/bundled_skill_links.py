"""Track the links and copies created for bundled skills, independently of discovery.

Native profiles may be provisioned after install-state.json is published. The
per-link receipts are also available to uninstall before the next install.
"""

from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile


def _receipt_dir(install):
    return Path(install) / 'runtime' / 'bundled-skill-links'


def _identity(info):
    return [info.st_dev, info.st_ino]


def _link_identity(info):
    return [*_identity(info), info.st_ctime_ns]


def path_aliases(path):
    path = Path(path).expanduser().absolute()
    try:
        return {path, path.parent.resolve(strict=False) / path.name}
    except (OSError, RuntimeError):
        return {path}


def record_paths(record):
    paths = path_aliases(record['path'])
    stored_path = record.get('resolved_path')
    if isinstance(stored_path, str):
        path = Path(stored_path)
        if path.is_absolute() and path.name == Path(record['path']).name:
            paths.add(path)
    return paths


def protected_path(path, roots):
    path = Path(path).absolute()
    return path in roots or any(parent in roots for parent in path.parents)


def _same_path(path, expected):
    try:
        return path.resolve(strict=False) == expected.resolve(strict=False)
    except (OSError, RuntimeError):
        return False


def points_to(path, source):
    try:
        raw = path.readlink()
    except OSError:
        return False
    return _same_path(path.parent / raw, source)


def _write_receipt(install, record):
    directory = _receipt_dir(install)
    if directory.is_symlink():
        raise OSError('bundled skill receipts directory is a symlink')
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    name = hashlib.sha256(os.fsencode(record['path'])).hexdigest() + '.json'
    fd, temporary = tempfile.mkstemp(dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(record, stream)
        os.replace(temporary, directory / name)
    finally:
        Path(temporary).unlink(missing_ok=True)


def _restore_staged_item(parent, parent_fd, stage, stage_fd, name):
    # Restore the same inode only if the public name is still free. Hard links
    # cannot restore directories. Keep those and any collisions in the stage.
    try:
        os.link(name, name, src_dir_fd=stage_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
        os.unlink(name, dir_fd=stage_fd)
    except (OSError, NotImplementedError):
        print(f'kept staged skill item: {parent / stage / name}', file=sys.stderr)


def _open_link(directory_fd, name):
    if hasattr(os, 'O_PATH'):
        flags = os.O_PATH | os.O_NOFOLLOW
    elif hasattr(os, 'O_SYMLINK'):
        flags = os.O_SYMLINK | os.O_NONBLOCK
    else:
        raise NotImplementedError('opening the symlink itself is unsupported')
    return os.open(name, flags, dir_fd=directory_fd)


@contextmanager
def _private_stage(parent_fd):
    stage = '.orrery-skill-' + secrets.token_hex(12)
    os.mkdir(stage, mode=0o700, dir_fd=parent_fd)
    try:
        stage_fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
        try:
            yield stage, stage_fd
        finally:
            os.close(stage_fd)
    finally:
        try:
            os.rmdir(stage, dir_fd=parent_fd)
        except OSError:
            # Failed restoration can leave user data in the stage.
            pass


def _file_digest(fd):
    # uninstall.sh can run under the system Python 3.10.
    os.lseek(fd, 0, os.SEEK_SET)
    digest = hashlib.sha256()
    while chunk := os.read(fd, 64 * 1024):
        digest.update(chunk)
    return digest.digest()


def _unlink_verified(parent, parent_fd, name, expected_id, *, regular=False):
    matches = stat.S_ISREG if regular else stat.S_ISLNK
    # Pin the entry inode before isolation so its number cannot be reused.
    try:
        link_fd = (os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
                   if regular else _open_link(parent_fd, name))
    except NotImplementedError:
        return False
    try:
        pinned = os.fstat(link_fd)
        if not matches(pinned.st_mode) or _link_identity(pinned) != expected_id:
            return False

        # rename changes ctime. Compare the pinned bytes across isolation too.
        if regular:
            digest = _file_digest(link_fd)
            if _link_identity(os.fstat(link_fd)) != expected_id:
                return False
        with _private_stage(parent_fd) as (stage, stage_fd):
            os.rename(name, name, src_dir_fd=parent_fd, dst_dir_fd=stage_fd)
            removed = False
            try:
                item = os.stat(name, dir_fd=stage_fd, follow_symlinks=False)
                # Moving an entry can change its ctime. The open descriptor
                # keeps the verified inode alive through this comparison.
                if matches(item.st_mode) and _identity(item) == _identity(pinned):
                    if regular and _file_digest(link_fd) != digest:
                        return False
                    os.unlink(name, dir_fd=stage_fd)
                    removed = True
                return removed
            finally:
                if not removed:
                    _restore_staged_item(parent, parent_fd, stage, stage_fd, name)
    finally:
        os.close(link_fd)


@contextmanager
def _publish_link(source, parent_fd, name):
    """Yield a handle to the published symlink, or None on a collision."""
    with _private_stage(parent_fd) as (_, stage_fd):
        os.symlink(source, name, dir_fd=stage_fd)
        link_fd = None
        published = False
        try:
            try:
                link_fd = _open_link(stage_fd, name)
                if stat.S_ISLNK(os.fstat(link_fd).st_mode):
                    os.link(name, name, src_dir_fd=stage_fd, dst_dir_fd=parent_fd, follow_symlinks=False)
                    published = True
            except (FileExistsError, NotImplementedError):
                pass
            except OSError as exc:
                if exc.errno not in (errno.ENOSYS, errno.ENOTSUP, errno.EPERM, errno.EXDEV):
                    raise
            finally:
                os.unlink(name, dir_fd=stage_fd)
            yield link_fd if published else None
        finally:
            if link_fd is not None:
                os.close(link_fd)


def create(install, path, source, *, native=False):
    """Record only the same symlink inode created in the private stage."""
    path, source = Path(path).absolute(), Path(source).absolute()
    parent = path.parent.resolve(strict=True)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        with _publish_link(source, fd, path.name) as link_fd:
            if link_fd is None:
                return False
            # Publishing and removing the private hard link can change ctime.
            # Capture the final stamp from the handle, never the public name.
            info = os.fstat(link_fd)
            try:
                entry = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                return False
            if not stat.S_ISLNK(entry.st_mode) or _link_identity(entry) != _link_identity(info):
                return False
            record = {'path': str(path), 'target': str(source),
                      'parent_id': _identity(os.fstat(fd)), 'link_id': _link_identity(info)}
            resolved_path = parent / path.name
            if resolved_path != path:
                record['resolved_path'] = str(resolved_path)
            if native:
                record['native'] = True
            try:
                _write_receipt(install, record)
            except OSError:
                _unlink_verified(parent, fd, path.name, record['link_id'])
                raise
            return True
    finally:
        os.close(fd)


def delegate_entry(product):
    return f"""---
name: delegate
description: Delegate to an ORRERY child and supervise its work.
user-invocable: true
---

Read `{product}` in full and follow it, including its supplement rule.
"""


def _migrated_delegate(path, source):
    # A consent-based migration leaves a real directory so sync cannot
    # follow a link into the installed product. Never claim ownership of it.
    if source.name != 'delegate' or path.is_symlink() or not path.is_dir():
        return False
    file = path / 'SKILL.md'
    expected = delegate_entry(source / 'SKILL.md').encode()
    try:
        return (not file.is_symlink() and file.is_file() and file.stat().st_size == len(expected)
                and list(path.iterdir()) == [file] and file.read_bytes() == expected)
    except OSError:
        return False


def ensure_native(install, path, source):
    if points_to(path, source) or _migrated_delegate(path, source):
        return
    if path.exists() or path.is_symlink():
        raise ValueError('owned_link_conflict')
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Standalone generator checks also run against source trees. Only an
    # installed product owns links to its own bundled skills directory.
    manifest = install / 'install-state.json'
    allowed = {install / 'skills' / path.name,
               install / 'integrations' / 'codex_app' / 'plugin' / 'skills' / path.name}
    if not manifest.is_symlink() and manifest.is_file() and source in allowed:
        if not create(install, path, source, native=True) and not points_to(path, source):
            raise ValueError('owned_link_conflict')
    else:
        path.symlink_to(source, target_is_directory=True)


def records(install, manifest_records):
    """Prefer a creation receipt over the manifest snapshot for the same path."""
    result = {record['path']: record for record in manifest_records}
    directory = _receipt_dir(install)
    if directory.is_symlink():
        return result.values()
    for path in sorted(directory.glob('*.json')):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            record = json.loads(path.read_text(encoding='utf-8'))
            if (isinstance(record, dict) and 'parent_id' in record and ('link_id' in record or 'file_id' in record)
                    and all(isinstance(record.get(key), str) for key in ('path', 'target'))):
                result[record['path']] = record
        except (OSError, ValueError):
            continue
    return result.values()


def check(install, record, *, remove=False):
    """Return the current state, optionally removing a verified link or copy."""
    # Path and target alone cannot establish ownership after replacement.
    if 'parent_id' not in record or not ('link_id' in record or 'file_id' in record):
        return 'unverified'
    path = Path(record['path']).expanduser().absolute()
    source = Path(record['target']).expanduser().absolute()
    skills = Path(install).absolute() / 'skills'
    codex_skills = Path(install).absolute() / 'integrations' / 'codex_app' / 'plugin' / 'skills'
    if source.name != path.name or not (_same_path(source.parent, skills) or _same_path(source.parent, codex_skills)):
        return 'unverified'
    try:
        parent = path.parent.resolve(strict=True)
        fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if record['parent_id'] != _identity(os.fstat(fd)):
                return 'unverified'
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            if 'file_id' in record:
                if not stat.S_ISDIR(info.st_mode) or _identity(info) != record.get('dir_id'):
                    return 'modified'
                child = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
                try:
                    if _identity(os.fstat(child)) != record['dir_id']:
                        return 'unverified'
                    item = os.stat('SKILL.md', dir_fd=child, follow_symlinks=False)
                    if not stat.S_ISREG(item.st_mode) or _link_identity(item) != record['file_id']:
                        return 'modified'
                    if os.listdir(child) != ['SKILL.md']:
                        return 'modified'
                    if remove:
                        if not _unlink_verified(path, child, 'SKILL.md', record['file_id'], regular=True):
                            return 'unverified'
                        if _identity(os.stat(path.name, dir_fd=fd, follow_symlinks=False)) != record['dir_id']:
                            return 'changed during removal'
                        try:
                            os.rmdir(path.name, dir_fd=fd)
                        except OSError:
                            return 'changed during removal'
                    return 'owned'
                finally:
                    os.close(child)
            if not stat.S_ISLNK(info.st_mode):
                return 'modified'
            raw = os.readlink(path.name, dir_fd=fd)
            if not _same_path(parent / raw, source):
                return 'retargeted'
            if record['link_id'] != _link_identity(info):
                return 'unverified'
            if remove and not _unlink_verified(parent, fd, path.name, record['link_id']):
                return 'unverified'
            return 'owned'
        finally:
            os.close(fd)
    except FileNotFoundError:
        return 'missing'
    except (OSError, RuntimeError):
        return 'unverified'


def install_copy(install, path, source):
    """Migrate verified links and refresh only unmodified installer copies."""
    install, path, source = (Path(arg).absolute() for arg in (install, path, source))
    old = None
    if path.is_symlink() or path.exists():
        manifest = install / 'install-state.json'
        previous = json.loads(manifest.read_text()) if manifest.is_file() else {}
        rows = previous.get('skill_links', []) + previous.get('skill_copies', [])
        old = next((r for r in records(install, rows) if r['path'] == str(path)), None)
        if not old or check(install, old) != 'owned':
            print(f"warning: Antigravity skill '{path.name}' already exists; leaving it untouched: {path}",
                  file=sys.stderr)
            return

    parent = path.parent.resolve(strict=True)
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        # Finish both writes before retiring the old entry. Renaming the whole
        # directory preserves the staged file identity recorded in the receipt.
        with _private_stage(fd) as (stage, child):
            published = False
            try:
                with os.fdopen(os.open('SKILL.md', os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                                       0o644, dir_fd=child), 'wb') as stream:
                    stream.write((source / 'SKILL.md').read_bytes())
                    stream.flush()
                    os.fsync(stream.fileno())
                    record = {'path': str(path), 'target': str(source),
                              'parent_id': _identity(os.fstat(fd)), 'dir_id': _identity(os.fstat(child)),
                              'file_id': _link_identity(os.fstat(stream.fileno()))}
                if parent != path.parent:
                    record['resolved_path'] = str(parent / path.name)
                _write_receipt(install, record)
                try:
                    if old and check(install, old, remove=True) != 'owned':
                        raise OSError(f'Antigravity skill changed during update: {path}')
                    os.rename(stage, path.name, src_dir_fd=fd, dst_dir_fd=fd)
                    published = True
                except OSError:
                    if old:
                        _write_receipt(install, old)
                    raise
            finally:
                if not published:
                    try:
                        os.unlink('SKILL.md', dir_fd=child)
                    except FileNotFoundError:
                        pass
    finally:
        os.close(fd)


if __name__ == '__main__':
    if sys.argv[1] == '--copy':
        install_copy(*sys.argv[2:])
        sys.exit(0)
    if not create(*sys.argv[1:]):
        print(f'could not verify publication of bundled skill link: {sys.argv[2]}', file=sys.stderr)
