"""Reject developer-machine identifiers in tracked text files."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest


ROOT = Path(__file__).resolve().parents[1]

# One UTF-8 literal per line. Prefix with "vault:", "hook:" or "orrery:"
# for the historical blob exception or a check-specific entry.
CONFIG = Path.home() / ".config" / "orrery" / "personal-identifiers"
MISSING = "personal identifier check skipped (no ~/.config/orrery/personal-identifiers)"


def _load_identifiers():
    try:
        lines = CONFIG.read_bytes().splitlines()
    except FileNotFoundError:
        return (), ()
    common, vault, hook, orrery = [], [], [], []
    groups = {b"vault": vault, b"hook": hook, b"orrery": orrery}
    for line in lines:
        if not line.strip():
            continue
        key, sep, value = line.strip().lower().partition(b":")
        if not sep:
            common.append(key)
        elif key in groups and value.strip():
            groups[key].append(value.strip())
        else:
            raise ValueError("Invalid personal identifier entry")
    if not common:
        raise ValueError("Expected at least one common personal identifier")
    return tuple(common + vault), tuple(vault)


IDENTIFIERS, VAULT_DIRECTORIES = _load_identifiers()


def _tracked_paths() -> set[str]:
    result = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=ROOT,
        check=True,
        stdout=subprocess.PIPE,
    )
    return {
        os.fsdecode(raw_path)
        for raw_path in result.stdout.split(b"\0")
        if raw_path
        and (
            (ROOT / os.fsdecode(raw_path)).exists()
            or (ROOT / os.fsdecode(raw_path)).is_symlink()
        )
    }


def _tracked_bytes(relative_path: str) -> bytes:
    path = ROOT / relative_path
    if path.is_symlink():
        return os.fsencode(os.readlink(path))
    return path.read_bytes()


@pytest.mark.skipif(not IDENTIFIERS, reason=MISSING)
def test_tracked_text_has_no_unapproved_personal_identifiers() -> None:
    for path in _tracked_paths():
        lowered = _tracked_bytes(path).lower()
        if any(pattern in lowered for pattern in IDENTIFIERS):
            pytest.fail("tracked personal identifier found")


@pytest.mark.skipif(not IDENTIFIERS, reason=MISSING)
def test_history_metadata_has_no_personal_identifiers() -> None:
    """Names, addresses and messages are as public as the files are.

    Rewriting file contents does not touch commit metadata, and the check that
    was supposed to notice looked only at tracked text. Two commits reached the
    publication candidate carrying the previous author identity, because the
    rewrite fixed the past while the repository's own git config kept minting
    new commits with the old name (2026-08-31).
    """

    fields = subprocess.run(
        ["git", "log", "--all", "--format=%an%n%ae%n%cn%n%ce%n%s%n%b"],
        capture_output=True,
        check=True,
        cwd=ROOT,
    ).stdout.lower()

    if any(pattern in fields for pattern in IDENTIFIERS):
        pytest.fail("commit metadata or messages carry personal identifiers")


@pytest.mark.skipif(not IDENTIFIERS, reason=MISSING)
def test_tracked_paths_have_no_personal_identifiers() -> None:
    """A file can carry an identifier in its name and nothing in its bytes."""

    for path in _tracked_paths():
        if any(pattern in os.fsencode(path).lower() for pattern in IDENTIFIERS):
            pytest.fail("tracked path carries a personal identifier")


ARCHIVE_MAGIC = (b"# v2 git bundle", b"# v3 git bundle", b"PACK")


def test_no_tracked_file_is_a_git_archive() -> None:
    """A repository committed as a file is a second repository.

    One was here: a tracked bundle carrying 720 commits, a third-party signing
    key, and the previous author identity. Nothing that reads this repository as
    text could see any of it, because a bundle is compressed Git objects — the
    scan that reported it clean read straight past it, and the reviewer who
    found it opened the file instead (2026-08-31).

    Checked by magic bytes rather than by extension, since the name is the part
    an author chooses.
    """

    for path in _tracked_paths():
        if _tracked_bytes(path)[:16].startswith(ARCHIVE_MAGIC):
            pytest.fail("tracked files contain Git archives")


def _cat_file_batch(shas) -> dict[str, tuple[str, bytes]]:
    """{sha: (type, content)} for every object, from a single git process.

    `git cat-file --batch` answers each sha with a header line
    `<sha> <type> <size>` followed by exactly <size> bytes and a newline;
    an unknown sha gets `<sha> missing` and no body.
    """
    output = subprocess.run(
        ["git", "cat-file", "--batch"],
        input="".join(f"{sha}\n" for sha in shas).encode("ascii"),
        capture_output=True,
        check=True,
        cwd=ROOT,
    ).stdout
    objects: dict[str, tuple[str, bytes]] = {}
    position = 0
    while position < len(output):
        newline = output.index(b"\n", position)
        header = output[position:newline].decode("ascii").split()
        position = newline + 1
        if len(header) < 3:
            objects[header[0]] = ("missing", b"")
            continue
        sha, kind, size = header[0], header[1], int(header[2])
        objects[sha] = (kind, output[position : position + size])
        position += size + 1
    return objects


# These Git object IDs identify complete historical revisions of this guard.
# Later edits at the same path must still pass the content scan.
LEGACY_GUARD_BLOBS = {
    "18fa39ae0124aff95d0afb7b07323f6eb217f7df",
    "f6993df715bfceaf2c0e395500676e9074665cb1",
    "b13ac0eca2ee83970ef05000d9dc8d4572739c29",
    "20e9d0acfa5b4435c013bfa9463a056c878c8b52",
    "059d072cd8a3a81ecdaaa3237531583ffea86a14",
    "88c4448155a437731774ab7127def3ebc690bd74",
    "056f1874d7a89fbf14fec3f38ca27a4775112faf",
    "39669837cea32346091f61db71f66b503f3dd390",
    "c09039344d05a17c729ce1e216feccc7c73a38d0",
}


def test_history_carries_no_git_archive_or_identifier() -> None:
    """The published history, not just the checkout at its tip.

    Publication exposes every reachable object. A file removed yesterday is
    still readable from the commit that carried it, so the working tree being
    clean says nothing about what a reader can fetch.
    """

    listing = subprocess.run(
        ["git", "rev-list", "--all", "--objects"],
        capture_output=True,
        check=True,
        text=True,
        cwd=ROOT,
    ).stdout.splitlines()

    # One `git cat-file --batch` for the whole listing. Two spawns per object
    # made this the slowest test in the suite once history passed 6,000
    # objects: 120 s and climbing with every commit, for work git does in
    # under a second when asked once.
    objects = _cat_file_batch(line.partition(" ")[0] for line in listing)

    archives: list[str] = []
    identifiers: list[str] = []
    for line in listing:
        sha, _, path = line.partition(" ")
        kind, payload = objects[sha]
        if path and any(
            pattern in path.lower().encode("utf-8") for pattern in IDENTIFIERS
        ):
            identifiers.append(sha)
        if kind != "blob":
            continue
        if payload[:16].startswith(ARCHIVE_MAGIC):
            archives.append(sha)
        if path == "tests/test_no_personal_identifiers.py" and sha in LEGACY_GUARD_BLOBS:
            continue
        # Older blobs deliberately recorded the vault as measurement provenance.
        lowered = payload.lower()
        if any(p in lowered and p not in VAULT_DIRECTORIES for p in IDENTIFIERS):
            identifiers.append(sha)

    assert not archives, "reachable history contains Git archives: " + ", ".join(
        archives
    )
    assert not identifiers, "reachable history carries identifiers: " + ", ".join(
        identifiers[:20]
    )


@pytest.mark.skipif(not IDENTIFIERS, reason=MISSING)
def test_refs_and_tags_carry_no_personal_identifiers() -> None:
    """Names of refs, and the messages inside annotated tags, publish too."""

    refs = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)%0a%(taggername)%0a"
         "%(taggeremail)%0a%(contents)"],
        capture_output=True,
        check=True,
        cwd=ROOT,
    ).stdout.lower()
    if any(pattern in refs for pattern in IDENTIFIERS):
        pytest.fail("refs or tags carry personal identifiers")


@pytest.mark.parametrize("kind", ("blob", "tree"))
@pytest.mark.parametrize("case", ("lower", "upper", "mixed"))
def test_history_guard_rejects_identifiers_in_paths(kind: str, case: str) -> None:
    """Exercise the real history guard/batch parser, without real Git history."""
    pattern = b"synthetic-marker"
    with patch.dict(globals(), IDENTIFIERS=(pattern,)):
        value = pattern.upper() if case == "upper" else pattern
        if case == "mixed":
            value = b"".join(
                bytes([byte]).upper() if index % 2 else bytes([byte]).lower()
                for index, byte in enumerate(pattern)
            )
        path = "fixture/" + value.decode("ascii") + "/entry.txt"
        sha = "1" * 40
        payload = b"clean synthetic content"
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(argv)
            assert kwargs["cwd"] == ROOT and kwargs["check"] is True
            if argv == ["git", "rev-list", "--all", "--objects"]:
                assert kwargs["text"] is True
                return subprocess.CompletedProcess(argv, 0, stdout=f"{sha} {path}\n")
            assert argv == ["git", "cat-file", "--batch"]
            assert kwargs["input"] == f"{sha}\n".encode("ascii")
            output = f"{sha} {kind} {len(payload)}\n".encode("ascii") + payload + b"\n"
            return subprocess.CompletedProcess(argv, 0, stdout=output)

        with patch.object(subprocess, "run", side_effect=fake_run):
            with pytest.raises(AssertionError, match="reachable history carries identifiers"):
                test_history_carries_no_git_archive_or_identifier()
        assert len(calls) == 2


def test_local_identifier_guard():
    """Run the real check against a synthetic index and an isolated home."""
    with tempfile.TemporaryDirectory() as directory:
        home = Path(directory)
        repo = home / "repo"
        guard = repo / "checks" / "test_guard.py"
        guard.parent.mkdir(parents=True)
        guard.write_bytes(Path(__file__).read_bytes())
        env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        for key in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE", "PYTEST_ADDOPTS"):
            env.pop(key, None)

        def run(*args):
            return subprocess.run(
                args, cwd=repo, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )

        assert run("git", "init", "-q").returncode == 0
        marker = b"fictional-test-marker"
        (repo / "sample file").write_bytes(b"clean\n" + marker.upper() + b"\n")
        assert run("git", "add", "sample file").returncode == 0
        checks = [
            (sys.executable, "-m", "pytest", "-q", "-rs",
             "checks/test_guard.py::test_tracked_text_has_no_unapproved_personal_identifiers"),
            ("bash", str(ROOT / ".githooks" / "pre-commit")),
        ]
        for check in checks:
            result = run(*check)
            assert result.returncode == 0
            assert b"personal identifier check skipped" in result.stdout

        config = home / ".config" / "orrery" / "personal-identifiers"
        config.parent.mkdir(parents=True)
        config.write_bytes(marker + b"\n")
        for check in checks:
            result = run(*check)
            assert result.returncode == 1
            assert b"personal identifier" in result.stdout
            assert marker not in result.stdout.lower()


def test_history_guard_exception_is_limited_to_old_revisions(monkeypatch):
    path = "tests/test_no_personal_identifiers.py"
    old = min(LEGACY_GUARD_BLOBS)
    marker = b"synthetic-history-marker"
    monkeypatch.setitem(globals(), "IDENTIFIERS", (marker,))
    monkeypatch.setitem(globals(), "VAULT_DIRECTORIES", ())

    def check(sha, name):
        listing = subprocess.CompletedProcess([], 0, stdout=f"{sha} {name}\n")
        with patch.object(subprocess, "run", return_value=listing):
            monkeypatch.setitem(globals(), "_cat_file_batch", lambda _: {sha: ("blob", marker)})
            test_history_carries_no_git_archive_or_identifier()

    check(old, path)
    with pytest.raises(AssertionError, match="reachable history carries identifiers"):
        check(old, "other.py")
    with pytest.raises(AssertionError, match="reachable history carries identifiers"):
        check("1" * 40, path)
