"""The largest timeout the library accepts, the same on every platform."""

from __future__ import annotations

__all__ = ["MAX_TIMEOUT_SECONDS"]

#: Largest timeout accepted, in whole seconds. Windows keeps a socket timeout as 2**31 - 1
#: milliseconds and fails a larger one only when the socket is used, far from the bad value;
#: one portable cap keeps the refusal identical on every platform.
MAX_TIMEOUT_SECONDS = 2147483
