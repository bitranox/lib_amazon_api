"""A hard per-call deadline: the caller gets control back after ``timeout`` seconds, always.

Taken from lib_shopify_graphql (adapters/shopify_sdk.py): a socket timeout bounds each blocking
read, not the whole exchange, so a peer that sends one byte now and then keeps a request alive
for ever. Running the exchange on a worker thread and waiting for its result with a timeout
bounds what the caller waits.
"""

from __future__ import annotations

import math
import threading
from concurrent.futures import Future
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = [
    "MAX_TIMEOUT_SECONDS",
    "call_with_deadline",
    "validate_timeout",
]

_T = TypeVar("_T")

#: Largest timeout accepted, in whole seconds. Windows keeps a socket timeout as 2**31 - 1
#: milliseconds and fails a larger one only when the socket is used, far from the bad value;
#: one portable cap keeps the refusal identical on every platform.
MAX_TIMEOUT_SECONDS = 2147483
_TIMEOUT_RANGE_MESSAGE = f"timeout must be a finite number of seconds greater than 0 and at most {MAX_TIMEOUT_SECONDS}"


def validate_timeout(timeout: object) -> float:
    """Return ``timeout`` as float seconds, refusing a value that cannot bound a request.

    Args:
        timeout: Candidate timeout in seconds.

    Returns:
        The timeout as a float.

    Raises:
        TypeError: ``timeout`` is not an int or float (a bool is refused too).
        ValueError: ``timeout`` is not finite, not above 0, or above 2147483 seconds.

    Examples:
        >>> validate_timeout(5)
        5.0
        >>> validate_timeout(0)
        Traceback (most recent call last):
        ...
        ValueError: timeout must be a finite number of seconds greater than 0 and at most 2147483
    """
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError("timeout must be a number of seconds")
    # An int too large for a float would make float() itself raise OverflowError.
    if isinstance(timeout, int) and timeout > MAX_TIMEOUT_SECONDS:
        raise ValueError(_TIMEOUT_RANGE_MESSAGE)
    seconds = float(timeout)
    if not (math.isfinite(seconds) and 0 < seconds <= MAX_TIMEOUT_SECONDS):
        raise ValueError(_TIMEOUT_RANGE_MESSAGE)
    return seconds


def call_with_deadline(work: Callable[[], _T], timeout: float) -> _T:
    """Run ``work`` on a worker thread; give the caller control back after ``timeout`` seconds.

    The worker is never waited for. On a timeout it may run on in the background until the
    peer closes or its socket's own timeout ends it. It is a daemon thread, so it never holds up
    the exit of the process.

    Args:
        work: Blocking call to run.
        timeout: Seconds the caller waits for ``work``.

    Returns:
        Whatever ``work`` returned.

    Raises:
        concurrent.futures.TimeoutError: ``work`` did not finish within ``timeout``.
        Exception: Whatever ``work`` raised.

    Examples:
        >>> call_with_deadline(lambda: 42, 1.0)
        42
    """
    # Not a ThreadPoolExecutor: Python joins its threads at interpreter exit, so a worker left
    # behind by a timeout (a peer trickling one byte now and then) would hold the process open.
    future: Future[_T] = Future()
    worker = threading.Thread(target=_run, args=(work, future), name="lib_amazon_api-http", daemon=True)
    worker.start()
    return future.result(timeout=timeout)


def _run(work: Callable[[], _T], future: Future[_T]) -> None:
    """Run ``work`` and hand its result or its exception to ``future``."""
    if not future.set_running_or_notify_cancel():
        return
    try:
        result = work()
    except BaseException as exc:  # handed to the waiting caller, who re-raises it
        future.set_exception(exc)
    else:
        future.set_result(result)
