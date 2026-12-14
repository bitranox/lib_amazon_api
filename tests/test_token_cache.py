"""The JSON token cache file: written through a temporary file nobody else can plant or read."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from lib_amazon_api.adapters.token_cache import JsonFileTokenCache

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.os_posix
def test_a_symlink_planted_at_a_predictable_temporary_name_is_left_alone(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious user data")
    planted = tmp_path / f".tokens.json.{os.getpid()}.tmp"
    planted.symlink_to(victim)
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", "Atza|token")

    assert victim.read_bytes() == b"precious user data"
    assert (planted.is_symlink(), planted.resolve()) == (True, victim.resolve())
    assert ((tmp_path / "tokens.json").is_symlink(), cache.get("key")) == (False, "Atza|token")


@pytest.mark.os_posix
def test_the_cache_file_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", "Atza|token")

    assert (tmp_path / "tokens.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.os_agnostic
def test_a_write_leaves_only_the_cache_file_and_its_lock(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", "Atza|token")
    cache.delete("key")

    # filelock keeps the lock file on POSIX and removes it on release on Windows.
    names = {path.name for path in tmp_path.iterdir()}
    assert names - {"tokens.json.lock"} == {"tokens.json"}
    assert cache.get("key") is None


@pytest.mark.os_agnostic
def test_a_conditional_delete_removes_only_the_value_it_was_told_of(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)
    cache.set("key", "newer")

    cache.delete("key", holding=lambda stored: stored == "refused")
    kept = cache.get("key")
    cache.delete("key", holding=lambda stored: stored == "newer")

    assert (kept, cache.get("key")) == ("newer", None)


@pytest.mark.os_posix
@pytest.mark.parametrize("first", ["get", "set"])
def test_a_cache_folder_made_on_the_first_use_is_its_owner_s_only(tmp_path: Path, first: str) -> None:
    # The lock file lives in the folder too; taking the lock must not make the folder first,
    # with the umask's mode, before the cache could make it owner-only.
    folder = tmp_path / "made" / "lib_amazon_api"
    cache = JsonFileTokenCache(folder / "tokens.json", lock_timeout=10.0)
    previous = os.umask(0o022)
    try:
        if first == "get":
            cache.get("key")
        else:
            cache.set("key", "Atza|token")
    finally:
        os.umask(previous)

    assert folder.stat().st_mode & 0o777 == 0o700
