"""The whole-call budget: one limit on everything a single operation call spends.

One call of a generated method may wait for the rate limiter, fetch an access token or a
Restricted Data Token, send several times and sleep between retries. Each exchange has its own
deadline (``request_timeout``), but nothing else bounded the sum. A :class:`CallBudget` does: it
is opened when :meth:`~lib_amazon_api.adapters.sp_api_transport.SpApiTransport.call` starts, and
every step asks it first. A wait that would reach the end of the budget raises
:class:`~lib_amazon_api.domain.errors.CallTimeoutError` at once instead of sleeping, and each
exchange's deadline shrinks to what is left.

The open budget is held in a context variable, because two steps reach the network through
code that takes no budget parameter: the Login with Amazon token request (behind the
:class:`~lib_amazon_api.application.ports.AccessTokenSource` port) and the Tokens API call for a
Restricted Data Token, which goes through a generated client and a second transport. Both end in
:class:`~lib_amazon_api.adapters.http.HttpxSender`, which reads :func:`active_budget`; the second
transport opens a budget of its own, never longer than what the outer one has left. The token
cache (:class:`~lib_amazon_api.adapters.token_cache.JsonFileTokenCache`) reads it too and waits for
its file lock no longer than the budget lasts.

A lock another thread holds while it fetches a token (the token providers let one caller fetch
while the others wait) is not timed here: that fetch runs under its own caller's budget, and the
waiting call checks its own budget again before it sends.
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.errors import CallTimeoutError

if TYPE_CHECKING:
    from collections.abc import Generator

    from ..application.ports import Clock

__all__ = [
    "CallBudget",
    "active_budget",
    "call_budget",
]

_ACTIVE: ContextVar[CallBudget | None] = ContextVar("lib_amazon_api_call_budget", default=None)


@dataclass(frozen=True, slots=True)
class CallBudget:
    """What one call may still spend, measured on its clock's monotonic time.

    Attributes:
        clock: The clock the budget is measured on.
        operation: The operation id, named in a :class:`CallTimeoutError`.
        seconds: The whole budget in seconds (for a nested call, at most what the outer call had left).
        ends_at: The monotonic time at which the budget is spent.

    Examples:
        >>> from lib_amazon_api.adapters.clock import SystemClock
        >>> budget = CallBudget.starting(SystemClock(), operation="getCatalogItem", seconds=600.0)
        >>> 599.0 < budget.remaining() <= 600.0
        True
    """

    clock: Clock
    operation: str
    seconds: float
    ends_at: float

    @classmethod
    def starting(cls, clock: Clock, *, operation: str, seconds: float, outer: CallBudget | None = None) -> CallBudget:
        """Return a budget of ``seconds`` from now, cut to what ``outer`` has left.

        Args:
            clock: The clock to measure on.
            operation: The operation id.
            seconds: The budget in seconds.
            outer: The budget of the call this one runs inside, or None.

        Returns:
            The budget.
        """
        if outer is not None:
            seconds = min(seconds, max(0.0, outer.remaining()))
        return cls(clock=clock, operation=operation, seconds=seconds, ends_at=clock.monotonic() + seconds)

    def remaining(self) -> float:
        """Return the seconds left; zero or less when the budget is spent."""
        return self.ends_at - self.clock.monotonic()

    def allow_wait(self, seconds: float, *, reason: str) -> None:
        """Return when a wait of ``seconds`` ends before the budget does; raise otherwise.

        A wait that would end exactly when the budget does is refused too: nothing would be
        left for the exchange it waits for.

        Args:
            seconds: The wait about to start.
            reason: What the wait is for, named in the error.

        Raises:
            CallTimeoutError: The wait would reach the end of the budget.

        Examples:
            >>> from lib_amazon_api.adapters.clock import SystemClock
            >>> budget = CallBudget.starting(SystemClock(), operation="getOrder", seconds=10.0)
            >>> budget.allow_wait(1.0, reason="a short wait")
            >>> budget.allow_wait(60.0, reason="a long wait")
            Traceback (most recent call last):
            ...
            lib_amazon_api.domain.errors.CallTimeoutError: getOrder stopped within its call budget of 10 seconds: a long wait would overrun it
        """
        if seconds >= self.remaining():
            raise CallTimeoutError(operation=self.operation, timeout=self.seconds, reason=reason)

    def ensure_left(self, *, operation: str) -> None:
        """Return when some of the budget is left; raise otherwise.

        Args:
            operation: The step's operation, named in the error.

        Raises:
            CallTimeoutError: Nothing of the budget is left.
        """
        if self.remaining() <= 0:
            raise CallTimeoutError(operation=operation, timeout=self.seconds, reason="the next exchange")

    def exchange_timeout(self, own: float, *, operation: str) -> float:
        """Return the deadline of the next exchange: ``own``, or less when the budget has less left.

        Args:
            own: The exchange's own deadline in seconds.
            operation: The exchange's operation (``lwa-token`` for a token request), named in the error.

        Returns:
            ``min(own, remaining)``, above zero.

        Raises:
            CallTimeoutError: Nothing of the budget is left.
        """
        left = self.remaining()
        if left <= 0:
            raise CallTimeoutError(operation=operation, timeout=self.seconds, reason="the next exchange")
        return min(own, left)


def active_budget() -> CallBudget | None:
    """Return the budget of the call running in this thread, or None outside a call."""
    return _ACTIVE.get()


@contextmanager
def call_budget(clock: Clock, *, operation: str, seconds: float) -> Generator[CallBudget]:
    """Open a budget for the ``with`` block, cut to what an enclosing call's budget has left.

    Args:
        clock: The clock to measure on.
        operation: The operation id.
        seconds: The budget in seconds.

    Yields:
        The budget, also returned by :func:`active_budget` inside the block.
    """
    budget = CallBudget.starting(clock, operation=operation, seconds=seconds, outer=_ACTIVE.get())
    token = _ACTIVE.set(budget)
    try:
        yield budget
    finally:
        _ACTIVE.reset(token)
