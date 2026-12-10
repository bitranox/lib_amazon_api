"""scripts/sync_models.py keeps only the spec trees and refuses an archive that could escape them.

The vendored copy under ``spec/`` is checked too: it must hold the pinned commit the facts file
and the generator are built on.
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest
from sync_models import SyncError, extract_spec, read_pinned, validate_commit

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SPEC_DIR = PROJECT_ROOT / "spec"
PINNED_COMMIT = "d2f82d9afd02b18f3ba8ac9c4773b06a3475eb01"
TOP = f"selling-partner-api-models-{PINNED_COMMIT}"


def _add_file(archive: tarfile.TarFile, name: str, data: bytes = b"x") -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    archive.addfile(info, io.BytesIO(data))


def _write_archive(path: Path, *, extra: tarfile.TarInfo | None = None, skip: str | None = None) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name in ("models/a/a.json", "schemas/r/r.json", "LICENSE", "NOTICE", "README.md", "clients/x.py"):
            if name != skip:
                _add_file(archive, f"{TOP}/{name}")
        if extra is not None:
            archive.addfile(extra)
    return path


@pytest.mark.os_agnostic
def test_only_the_spec_trees_and_licence_files_are_kept(tmp_path: Path) -> None:
    archive = _write_archive(tmp_path / "a.tar.gz")
    target = tmp_path / "out"
    target.mkdir()

    written = extract_spec(archive, target=target)

    kept = sorted(str(p.relative_to(target).as_posix()) for p in target.rglob("*") if p.is_file())
    assert kept == ["LICENSE", "NOTICE", "models/a/a.json", "schemas/r/r.json"]
    assert written == 4


@pytest.mark.os_agnostic
def test_a_member_climbing_out_of_the_target_is_refused(tmp_path: Path) -> None:
    climber = tarfile.TarInfo(f"{TOP}/models/../../evil.json")
    archive = _write_archive(tmp_path / "a.tar.gz", extra=climber)
    target = tmp_path / "out"
    target.mkdir()

    with pytest.raises(SyncError, match="escapes the target"):
        extract_spec(archive, target=target)
    assert not (tmp_path / "evil.json").exists()


@pytest.mark.os_agnostic
def test_a_link_member_is_refused(tmp_path: Path) -> None:
    link = tarfile.TarInfo(f"{TOP}/models/link.json")
    link.type = tarfile.SYMTYPE
    link.linkname = "/etc/passwd"
    archive = _write_archive(tmp_path / "a.tar.gz", extra=link)
    target = tmp_path / "out"
    target.mkdir()

    with pytest.raises(SyncError, match="neither a file nor a directory"):
        extract_spec(archive, target=target)


@pytest.mark.os_agnostic
def test_an_archive_without_the_notice_is_refused(tmp_path: Path) -> None:
    archive = _write_archive(tmp_path / "a.tar.gz", skip="NOTICE")
    target = tmp_path / "out"
    target.mkdir()

    with pytest.raises(SyncError, match="archive lacks NOTICE"):
        extract_spec(archive, target=target)


@pytest.mark.os_agnostic
def test_a_short_sha_is_refused() -> None:
    with pytest.raises(SyncError, match="not a full 40-character commit sha"):
        validate_commit(PINNED_COMMIT[:7])


@pytest.mark.os_agnostic
def test_the_vendored_spec_is_the_pinned_commit() -> None:
    assert read_pinned(SPEC_DIR) == PINNED_COMMIT
    assert (SPEC_DIR / "models" / "catalog-items-api-model" / "catalogItems_2022-04-01.json").is_file()
    assert (SPEC_DIR / "LICENSE").is_file()
    assert (SPEC_DIR / "NOTICE").is_file()


@pytest.mark.os_agnostic
def test_the_vendored_spec_holds_every_model_file() -> None:
    models = sorted((SPEC_DIR / "models").rglob("*.json"))
    stubs = sorted((SPEC_DIR / "models").rglob("*.md"))

    assert len(models) == 73
    assert len(stubs) == 4
