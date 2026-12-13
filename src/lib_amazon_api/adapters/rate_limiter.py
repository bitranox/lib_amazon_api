"""Client-side rate limiting: one token bucket per caller identity and operation.

The SP-API limits each operation per account-application pair (sp-api-facts.md section 4), so a
bucket is keyed by the caller identity (application, selling partner, region) plus the
operation. Where Amazon's rate-limit page names an application-wide rate, one more bucket per
application and operation is shared by every selling partner. A call waits until every bucket it
needs holds a token, then takes one from each.

The buckets start from the generated :class:`~lib_amazon_api.domain.rate_limit.RateLimitSpec`;
a ``x-amzn-RateLimit-Limit`` answer header moves the bucket to the rate Amazon states (never
below :data:`MIN_OBSERVED_RATE`), and a 429 empties it. Against the sandbox every operation gets 5
requests per second, burst 15.
"""

from __future__ import annotations

import logging
import math
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..domain.rate_limit import TokenBucket

if TYPE_CHECKING:
    from ..application.operations import OperationSpec
    from ..application.ports import Clock
    from .call_budget import CallBudget

__all__ = [
    "MIN_OBSERVED_RATE",
    "SANDBOX_BURST",
    "SANDBOX_RATE",
    "CallerIdentity",
    "RateLimiter",
    "parse_rate_header",
]

#: The sandbox's limits for every operation (sp-api-facts.md section 4).
SANDBOX_RATE = 5.0
SANDBOX_BURST = 15

#: The lowest rate an ``x-amzn-RateLimit-Limit`` header may set, in requests per second: the
#: lowest rate any model or rate-limit page documents (Orders 2026-01-01 searchOrders, 0.0056,
#: sp-api-facts.md section 4), one request about every 179 seconds. A lower header comes from a
#: broken or hostile answer, not from a usage plan anyone documents, and trusting it would let one
#: header stall every later call of the operation (0.0001 means a 10000 second wait).
MIN_OBSERVED_RATE = 0.0056

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CallerIdentity:
    """Who calls: the unit Amazon counts a rate limit against.

    Attributes:
        application: The LWA client id.
        partner: The selling partner id, or the grantless scope for a grantless call.
        region: The region code.
    """

    application: str
    partner: str
    region: str


def parse_rate_header(value: str | None) -> float | None:
    """Return the rate an ``x-amzn-RateLimit-Limit`` header states, or None when unusable.

    Examples:
        >>> parse_rate_header("2.0"), parse_rate_header("0.0167")
        (2.0, 0.0167)
        >>> parse_rate_header(None), parse_rate_header("fast"), parse_rate_header("0"), parse_rate_header("nan")
        (None, None, None, None)
    """
    if value is None:
        return None
    try:
        rate = float(value.strip())
    except ValueError:
        return None
    return rate if math.isfinite(rate) and rate > 0 else None


class RateLimiter:
    """Holds the buckets of one process and makes callers wait for their turn."""

    def __init__(self, *, clock: Clock, sandbox: bool = False) -> None:
        """Create an empty limiter.

        Args:
            clock: Supplies monotonic time and sleeps.
            sandbox: Apply the sandbox limits instead of each operation's own.
        """
        self._clock = clock
        self._sandbox = sandbox
        self._buckets: dict[tuple[object, str], TokenBucket] = {}
        self._clamp_warned: set[str] = set()
        self._lock = threading.Lock()

    def _bucket(self, key: tuple[object, str], *, rate: float, burst: int, now: float) -> TokenBucket:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = self._buckets[key] = TokenBucket(rate=rate, burst=burst, now=now)
        return bucket

    def _buckets_for(self, identity: CallerIdentity, spec: OperationSpec, now: float) -> list[TokenBucket]:
        if self._sandbox:
            return [self._bucket((identity, spec.key), rate=SANDBOX_RATE, burst=SANDBOX_BURST, now=now)]
        limit = spec.rate_limit
        buckets = [self._bucket((identity, spec.key), rate=limit.rate, burst=limit.burst, now=now)]
        if limit.application_rate is not None:
            application = ("application", identity.application)
            burst = max(1, math.ceil(limit.application_rate))
            buckets.append(self._bucket((application, spec.key), rate=limit.application_rate, burst=burst, now=now))
        return buckets

    def acquire(self, identity: CallerIdentity, spec: OperationSpec, *, budget: CallBudget | None = None) -> float:
        """Wait until the call may go, then take its tokens.

        Args:
            identity: Who calls.
            spec: The operation.
            budget: The call's budget; a wait that would reach its end is refused before it starts.

        Returns:
            The seconds waited.

        Raises:
            lib_amazon_api.domain.errors.CallTimeoutError: The wait would reach the end of
                ``budget``; no token was taken.
        """
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock.monotonic()
                buckets = self._buckets_for(identity, spec, now)
                wait = max(bucket.available_in(now=now) for bucket in buckets)
                if wait <= 0:
                    for bucket in buckets:
                        bucket.take(now=now)
                    return waited
            if budget is not None:
                budget.allow_wait(wait, reason=f"the rate limiter's wait of {wait:g} seconds")
            self._clock.sleep(wait)
            waited += wait

    def observe_rate(self, identity: CallerIdentity, spec: OperationSpec, header: str | None) -> None:
        """Move the operation's bucket to the rate an answer header states (ignored in the sandbox).

        A rate below :data:`MIN_OBSERVED_RATE` is raised to it, with one warning per operation.

        Args:
            identity: As for :meth:`acquire`.
            spec: The operation.
            header: The ``x-amzn-RateLimit-Limit`` value, or None.
        """
        rate = parse_rate_header(header)
        if rate is None or self._sandbox:
            return
        with self._lock:
            if rate < MIN_OBSERVED_RATE:
                if spec.key not in self._clamp_warned:
                    self._clamp_warned.add(spec.key)
                    logger.warning("%s: x-amzn-RateLimit-Limit %r is below the floor; using %s requests per second", spec.key, rate, MIN_OBSERVED_RATE)
                rate = MIN_OBSERVED_RATE
            now = self._clock.monotonic()
            bucket = self._bucket((identity, spec.key), rate=rate, burst=spec.rate_limit.burst, now=now)
            if bucket.rate != rate:
                bucket.set_rate(rate, now=now)

    def throttled(self, identity: CallerIdentity, spec: OperationSpec) -> None:
        """Empty the operation's bucket after a 429 answer.

        Args:
            identity: As for :meth:`acquire`.
            spec: The operation.
        """
        with self._lock:
            now = self._clock.monotonic()
            for bucket in self._buckets_for(identity, spec, now)[:1]:
                bucket.drain(now=now)

    def rate_of(self, identity: CallerIdentity, spec: OperationSpec) -> float | None:
        """Return the current rate of the operation's bucket, or None before its first call."""
        with self._lock:
            bucket = self._buckets.get((identity, spec.key))
            return None if bucket is None else bucket.rate
