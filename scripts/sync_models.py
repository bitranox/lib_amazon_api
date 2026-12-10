"""Vendor Amazon's Selling Partner API models into ``spec/`` at one pinned commit.

The generator reads only ``spec/``; this script is the one way that copy changes. It downloads
the source archive of ``amzn/selling-partner-api-models`` at a given commit, keeps ``models/``,
``schemas/``, ``LICENSE`` and ``NOTICE``, replaces the previous copy and records the commit in
``spec/PINNED``.

Usage::

    python scripts/sync_models.py                 # re-sync the commit in spec/PINNED
    python scripts/sync_models.py --commit <sha>  # move the pin to another commit

The archive is untrusted input: members that are links, absolute or that climb out of the
target are refused rather than skipped, so a malformed archive cannot write outside ``spec/``.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

__all__ = [
    "ARCHIVE_URL",
    "KEPT_FILES",
    "KEPT_TREES",
    "SyncError",
    "extract_spec",
    "main",
    "read_pinned",
    "validate_commit",
]

#: Source archive of one commit; GitHub serves it as a gzip tarball with one top-level directory.
ARCHIVE_URL = "https://codeload.github.com/amzn/selling-partner-api-models/tar.gz/{commit}"
#: Directories copied from the archive, relative to its top-level directory.
KEPT_TREES = ("models", "schemas")
#: Single files copied from the archive (the Apache-2.0 licence and its notice).
KEPT_FILES = ("LICENSE", "NOTICE")

_SHA_PATTERN = re.compile(r"[0-9a-f]{40}")
_DOWNLOAD_TIMEOUT_SECONDS = 120.0
_PINNED_NAME = "PINNED"
# A member path needs the archive's top-level directory plus at least one part below it.
_MIN_MEMBER_PARTS = 2


class SyncError(Exception):
    """The archive or the requested commit cannot be vendored."""


@dataclass(frozen=True, slots=True)
class _Member:
    """One archive member that is kept, with its path below the archive's top directory."""

    info: tarfile.TarInfo
    relative: PurePosixPath


def validate_commit(commit: str) -> str:
    """Return ``commit`` if it is a full 40-character lowercase hex sha.

    Args:
        commit: Candidate commit sha.

    Returns:
        The same sha.

    Raises:
        SyncError: ``commit`` is not a full sha (a short sha could name another commit later).

    Examples:
        >>> validate_commit("d2f82d9afd02b18f3ba8ac9c4773b06a3475eb01")
        'd2f82d9afd02b18f3ba8ac9c4773b06a3475eb01'
    """
    if not _SHA_PATTERN.fullmatch(commit):
        raise SyncError(f"not a full 40-character commit sha: {commit!r}")
    return commit


def read_pinned(spec_dir: Path) -> str:
    """Return the commit recorded in ``spec_dir/PINNED``.

    Args:
        spec_dir: The vendored spec directory.

    Returns:
        The pinned commit sha.

    Raises:
        SyncError: The file is missing or does not hold one full sha.
    """
    pinned = spec_dir / _PINNED_NAME
    try:
        text = pinned.read_text(encoding="utf-8")
    except OSError as exc:
        raise SyncError(f"cannot read {pinned}: {exc.strerror}") from None
    return validate_commit(text.strip())


def _kept_relative(name: str) -> PurePosixPath | None:
    """Return a member's path below the top directory when it is kept, else None."""
    parts = PurePosixPath(name).parts
    if len(parts) < _MIN_MEMBER_PARTS:
        return None
    relative = PurePosixPath(*parts[1:])
    if relative.parts[0] in KEPT_TREES or str(relative) in KEPT_FILES:
        return relative
    return None


def _check_member(info: tarfile.TarInfo) -> None:
    """Refuse a member that is not a plain file or directory, or whose path is not safe."""
    path = PurePosixPath(info.name)
    if path.is_absolute() or ".." in path.parts:
        raise SyncError(f"archive member escapes the target: {info.name!r}")
    if not (info.isfile() or info.isdir()):
        raise SyncError(f"archive member is neither a file nor a directory: {info.name!r}")


def _kept_members(archive: tarfile.TarFile) -> list[_Member]:
    """Return the members to copy, after checking every member of the archive."""
    kept: list[_Member] = []
    for info in archive.getmembers():
        _check_member(info)
        relative = _kept_relative(info.name)
        if relative is not None and info.isfile():
            kept.append(_Member(info=info, relative=relative))
    return kept


def _copy_member(archive: tarfile.TarFile, member: _Member, target: Path) -> None:
    """Write one kept file below ``target``."""
    source = archive.extractfile(member.info)
    if source is None:
        raise SyncError(f"archive member has no content: {member.info.name!r}")
    destination = target.joinpath(*member.relative.parts)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with source, destination.open("wb") as sink:
        shutil.copyfileobj(source, sink)


def extract_spec(archive_path: Path, *, target: Path) -> int:
    """Copy the kept trees and files of a downloaded archive into an empty ``target``.

    Args:
        archive_path: The gzip tarball of one commit.
        target: An empty directory that receives ``models/``, ``schemas/``, ``LICENSE`` and
            ``NOTICE``.

    Returns:
        The number of files written.

    Raises:
        SyncError: A member is unsafe, or a kept tree or file is missing from the archive.
    """
    with tarfile.open(archive_path, "r:gz") as archive:
        members = _kept_members(archive)
        for member in members:
            _copy_member(archive, member, target)
    missing = [name for name in (*KEPT_TREES, *KEPT_FILES) if not (target / name).exists()]
    if missing:
        raise SyncError(f"archive lacks {', '.join(missing)}")
    return len(members)


def _download(commit: str, destination: Path) -> None:
    """Stream the archive of ``commit`` into ``destination``."""
    url = ARCHIVE_URL.format(commit=commit)
    # The URL is a fixed https host with a validated sha, never caller-supplied text.
    with urllib.request.urlopen(url, timeout=_DOWNLOAD_TIMEOUT_SECONDS) as response, destination.open("wb") as sink:  # noqa: S310 - the URL is the fixed https archive URL plus a validated hex sha
        shutil.copyfileobj(response, sink)


def _replace_spec(staged: Path, spec_dir: Path, commit: str) -> None:
    """Swap the staged copy in for the current one and record the commit."""
    for name in KEPT_TREES:
        shutil.rmtree(spec_dir / name, ignore_errors=True)
    spec_dir.mkdir(parents=True, exist_ok=True)
    for name in (*KEPT_TREES, *KEPT_FILES):
        shutil.move(str(staged / name), str(spec_dir / name))
    (spec_dir / _PINNED_NAME).write_text(commit + "\n", encoding="utf-8")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Vendor the Selling Partner API models at one pinned commit.")
    parser.add_argument("--commit", help="full commit sha to vendor (default: the one in spec/PINNED)")
    parser.add_argument("--spec-dir", type=Path, default=Path(__file__).resolve().parent.parent / "spec")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Download, check and vendor the models at one commit.

    Args:
        argv: Command-line arguments without the program name; ``sys.argv[1:]`` when None.

    Returns:
        0 on success, 2 when the archive or the commit is refused.
    """
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    spec_dir: Path = args.spec_dir
    try:
        commit = validate_commit(args.commit) if args.commit else read_pinned(spec_dir)
        with tempfile.TemporaryDirectory(prefix="sync_models-") as scratch:
            archive_path = Path(scratch) / "models.tar.gz"
            staged = Path(scratch) / "staged"
            staged.mkdir()
            _download(commit, archive_path)
            count = extract_spec(archive_path, target=staged)
            _replace_spec(staged, spec_dir, commit)
    except (SyncError, OSError) as exc:
        sys.stderr.write(f"sync_models: {exc}\n")
        return 2
    sys.stdout.write(f"vendored {count} files at {commit} into {spec_dir}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
