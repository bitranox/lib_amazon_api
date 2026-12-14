"""A token cache in one JSON file, shared by processes through a file lock.

Implements :class:`~lib_amazon_api.application.ports.TokenCache` as in lib_shopify_graphql
(adapters/cache_json.py), with two changes: the file is written to a temporary file with a
random name, created exclusively (never through a link someone planted) with mode 0600, and
renamed into place, so on POSIX it is never readable by others, not even for the moment between
a write and a chmod (on Windows the mode sets no access list: the file takes its folder's, and
the default folder under ``%LOCALAPPDATA%`` is the user's own); and a storage failure of any
kind is a cache miss, never an error, because the token can always be fetched again.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import TYPE_CHECKING

from filelock import FileLock, Timeout

from .call_budget import active_budget
from .wire import parse_json_object

if TYPE_CHECKING:
    from collections.abc import Callable

    from filelock import AcquireReturnProxy

__all__ = ["JsonFileTokenCache"]

logger = logging.getLogger(__name__)

_DIR_MODE = 0o700
_STORAGE_ERRORS = (Timeout, OSError, ValueError)

# The cache files whose write failure was already logged at WARNING in this process; later
# failures go to DEBUG, so an unwritable cache folder warns once rather than on every token.
_WARNED: set[Path] = set()
_WARNED_LOCK = threading.Lock()


def _first_failure(path: Path) -> bool:
    """Tell whether no write failure of ``path`` was logged at WARNING yet, and mark it logged."""
    with _WARNED_LOCK:
        if path in _WARNED:
            return False
        _WARNED.add(path)
        return True


class JsonFileTokenCache:
    """Stores string values by key in one JSON object file.

    Examples:
        >>> import tempfile
        >>> from pathlib import Path
        >>> cache = JsonFileTokenCache(Path(tempfile.mkdtemp()) / "tokens.json", lock_timeout=10.0)
        >>> cache.set("k", "v", stale=lambda value: False)
        >>> cache.get("k"), cache.get("other")
        ('v', None)
    """

    def __init__(self, path: Path, *, lock_timeout: float) -> None:
        """Create the cache; its folder (owner-only) appears on the first use, the file on the first write.

        Args:
            path: The JSON file.
            lock_timeout: Seconds to wait for the lock before treating the call as a miss; inside
                an operation call at most what its budget has left.
        """
        self.path = path
        self._lock_timeout = lock_timeout
        self._lock = FileLock(path.with_name(path.name + ".lock"))

    def _locked(self) -> AcquireReturnProxy[FileLock]:
        """Take the file lock, after making the folder owner-only if it is missing.

        Taking the lock creates its file, and with it a missing folder in the umask's mode; made
        first, the folder is the owner's only. Inside an operation call the wait for the lock
        ends with the call's budget, when that is sooner than ``lock_timeout``; with nothing left
        the lock is tried once.

        Raises:
            filelock.Timeout: The lock was not free in time.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=_DIR_MODE)
        budget = active_budget()
        wait = self._lock_timeout if budget is None else max(0.0, min(self._lock_timeout, budget.remaining()))
        return self._lock.acquire(timeout=wait)

    def get(self, key: str) -> str | None:
        """Return the value stored under ``key``, or None (also when the file cannot be read)."""
        try:
            with self._locked():
                return self._read().get(key)
        except _STORAGE_ERRORS as exc:
            logger.debug("token cache read failed: %s", type(exc).__name__)
            return None

    def set(self, key: str, value: str, *, stale: Callable[[str], bool]) -> None:
        """Store ``value`` under ``key``; a storage failure is logged and ignored.

        Args:
            key: The key.
            value: The value.
            stale: Tells which stored values nobody can use any more; their entries are dropped
                in the same write, so the file does not grow with every key it was ever given.
        """

        def store(data: dict[str, str]) -> bool:
            for other in [other for other, stored in data.items() if other != key and stale(stored)]:
                del data[other]
            data[key] = value
            return True

        self._update(store)

    def delete(self, key: str, *, holding: Callable[[str], bool] | None = None) -> None:
        """Remove ``key``; a storage failure is logged and ignored.

        Args:
            key: The key.
            holding: When given, remove ``key`` only while ``holding(stored value)`` is True,
                decided under the file lock (another process may have stored a newer value).
        """

        def remove(data: dict[str, str]) -> bool:
            stored = data.get(key)
            if stored is None or (holding is not None and not holding(stored)):
                return False
            del data[key]
            return True

        self._update(remove)

    def _update(self, change: Callable[[dict[str, str]], bool]) -> None:
        """Apply ``change`` to the stored data under the lock; write only when it returns True."""
        try:
            with self._locked():
                data = self._read()
                if change(data):
                    self._write(data)
        except _STORAGE_ERRORS as exc:
            # Only the class name and the path: neither the token nor the error text, which can
            # carry file content, reaches the log.
            level = logging.WARNING if _first_failure(self.path) else logging.DEBUG
            logger.log(
                level,
                "token cache %s could not be written (%s): tokens are not shared with other processes until it can",
                self.path,
                type(exc).__name__,
            )

    def _read(self) -> dict[str, str]:
        try:
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return {}
        # A damaged file reads as empty and is replaced by the next write.
        loaded = parse_json_object(raw) or {}
        return {key: value for key, value in loaded.items() if isinstance(value, str)}

    def _write(self, data: dict[str, str]) -> None:
        # mkstemp: O_CREAT | O_EXCL (O_NOFOLLOW where the OS has it), binary, mode 0600, a random name.
        descriptor, name = tempfile.mkstemp(dir=self.path.parent, prefix=f".{self.path.name}.", suffix=".tmp")
        temporary = Path(name)
        try:
            with os.fdopen(descriptor, "wb") as sink:
                sink.write(json.dumps(data, sort_keys=True).encode("utf-8"))
            temporary.replace(self.path)
        finally:
            temporary.unlink(missing_ok=True)
