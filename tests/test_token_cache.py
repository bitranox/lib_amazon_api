"""The JSON token cache file: written through a temporary file nobody else can plant or read."""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest
from filelock import FileLock

from lib_amazon_api.adapters.call_budget import call_budget
from lib_amazon_api.adapters.clock import SystemClock
from lib_amazon_api.adapters.token_cache import JsonFileTokenCache

if TYPE_CHECKING:
    from pathlib import Path


def _keep_all(value: str) -> bool:
    del value
    return False


@pytest.mark.os_posix
def test_a_symlink_planted_at_a_predictable_temporary_name_is_left_alone(tmp_path: Path) -> None:
    victim = tmp_path / "victim.txt"
    victim.write_bytes(b"precious user data")
    planted = tmp_path / f".tokens.json.{os.getpid()}.tmp"
    planted.symlink_to(victim)
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", value="Atza|token", stale=_keep_all)

    assert victim.read_bytes() == b"precious user data"
    assert (planted.is_symlink(), planted.resolve()) == (True, victim.resolve())
    assert ((tmp_path / "tokens.json").is_symlink(), cache.get("key")) == (False, "Atza|token")


@pytest.mark.os_posix
def test_the_cache_file_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", value="Atza|token", stale=_keep_all)

    assert (tmp_path / "tokens.json").stat().st_mode & 0o777 == 0o600


@pytest.mark.os_agnostic
def test_a_write_leaves_only_the_cache_file_and_its_lock(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)

    cache.set("key", value="Atza|token", stale=_keep_all)
    cache.delete("key")

    # filelock keeps the lock file on POSIX and removes it on release on Windows.
    names = {path.name for path in tmp_path.iterdir()}
    assert names - {"tokens.json.lock"} == {"tokens.json"}
    assert cache.get("key") is None


@pytest.mark.os_agnostic
def test_a_conditional_delete_removes_only_the_value_it_was_told_of(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)
    cache.set("key", value="newer", stale=_keep_all)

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
            cache.set("key", value="Atza|token", stale=_keep_all)
    finally:
        os.umask(previous)

    assert folder.stat().st_mode & 0o777 == 0o700


# Far above the call budget below, so a wait that ignores the budget cannot pass for one that keeps it.
_LONG_LOCK_WAIT = 30.0


@pytest.mark.os_agnostic
@pytest.mark.parametrize("step", ["get", "set"])
def test_a_lock_held_elsewhere_is_waited_for_only_as_long_as_the_call_budget_lasts(tmp_path: Path, step: str) -> None:
    path = tmp_path / "tokens.json"
    cache = JsonFileTokenCache(path, lock_timeout=_LONG_LOCK_WAIT)
    cache.set("key", value="Atza|old", stale=_keep_all)
    held = FileLock(path.with_name(path.name + ".lock"))

    with held, call_budget(SystemClock(), operation="getOrder", seconds=0.5):
        started = time.perf_counter()
        if step == "get":
            assert cache.get("key") is None
        else:
            cache.set("key", value="Atza|new", stale=_keep_all)
        waited = time.perf_counter() - started

    assert waited < _LONG_LOCK_WAIT / 3
    assert cache.get("key") == "Atza|old"


@pytest.mark.os_agnostic
def test_a_spent_call_budget_still_reads_a_free_cache(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=_LONG_LOCK_WAIT)
    cache.set("key", value="Atza|token", stale=_keep_all)

    with call_budget(SystemClock(), operation="getOrder", seconds=0.000001):
        time.sleep(0.01)
        found = cache.get("key")

    assert found == "Atza|token"


@pytest.mark.os_agnostic
def test_a_write_drops_the_other_entries_its_stale_predicate_names(tmp_path: Path) -> None:
    cache = JsonFileTokenCache(tmp_path / "tokens.json", lock_timeout=10.0)
    cache.set("old", value="stale", stale=_keep_all)
    cache.set("other", value="live", stale=_keep_all)

    cache.set("mine", value="stale", stale=lambda value: value == "stale")

    assert [cache.get(key) for key in ("old", "other", "mine")] == [None, "live", "stale"]
