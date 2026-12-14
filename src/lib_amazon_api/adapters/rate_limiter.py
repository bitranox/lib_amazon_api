"""Client-side rate limiting: one token bucket per caller identity and operation.

The SP-API limits each operation per account-application pair (sp-api-facts.md section 4), so a
bucket is keyed by the caller identity (application, selling partner, region) plus the
operation. Where Amazon's rate-limit page names an application-wide rate, one more bucket per
application and operation is shared by every selling partner. A call waits until every bucket it
needs holds a token, then takes one from each.

The buckets start from the generated :class:`~lib_amazon_api.domain.rate_limit.RateLimitSpec`;
a ``x-amzn-RateLimit-Limit`` answer header moves the bucket to the rate Amazon states (never
below :data:`MIN_OBSERVED_RATE`), and a 429 empties it. Against the sandbox every operation without
an override gets 5 requests per second, burst 15, and no application-wide bucket.

A :class:`~lib_amazon_api.domain.rate_limit.RatePolicy` (``[amazon.rate_limit]``) adjusts those
numbers for the process: an override replaces an operation's rate and burst, in production and in
the sandbox alike (and an answer header no longer moves it), and raises the operation's
application-wide rate and burst to its own where they are lower; ``share`` then cuts every rate and
burst to this process's part, and a disabled policy lets every call go at once.

A bucket is kept for each caller and operation called. Once many are held, a new one first drops
those that refilled to their full burst at the rate they started with: a new bucket would be the
same, so a process serving many selling partners does not grow with every one it ever served.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ..domain.rate_limit import RatePolicy, TokenBucket

if TYPE_CHECKING:
    from ..application.operations import OperationSpec
    from ..application.ports import Clock
    from ..domain.operation_key import OperationKey
    from ..domain.rate_limit import RateOverride
    from .call_budget import CallBudget

__all__ = [
    "MAX_OBSERVED_RATE",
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

#: The highest rate an ``x-amzn-RateLimit-Limit`` header may state, in requests per second: the
#: ceiling ``[amazon.rate_limit]`` overrides have, twice the highest rate any model documents
#: (500). A higher header comes from a broken or hostile answer and is ignored, because trusting
#: it would switch the client-side pacing of the operation off.
MAX_OBSERVED_RATE = 1000.0

# Up to 6 digits, an optional fraction of up to 6 digits: every rate Amazon documents (0.0056 to 500).
_RATE_HEADER = re.compile(r"[0-9]{1,6}(?:\.[0-9]{1,6})?")

logger = logging.getLogger(__name__)

# Amazon's numbers as they are: the limiter of a caller who passes no policy.
_AS_AMAZON_STATES = RatePolicy(enabled=True, share=1.0, overrides=())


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

    Only a plain decimal number (ASCII digits, an optional fraction) above 0 and at most
    :data:`MAX_OBSERVED_RATE` is read: ``float()`` alone would also take ``1_000``, exponents and
    digits of other scripts, and a garbled header must not move the bucket.

    Examples:
        >>> parse_rate_header("2.0"), parse_rate_header("0.0167")
        (2.0, 0.0167)
        >>> parse_rate_header(None), parse_rate_header("fast"), parse_rate_header("0"), parse_rate_header("1e300")
        (None, None, None, None)
    """
    if value is None or _RATE_HEADER.fullmatch(value.strip(" \t")) is None:
        return None
    rate = float(value)
    return rate if 0 < rate <= MAX_OBSERVED_RATE else None


@dataclass(frozen=True, slots=True)
class _ApplicationWide:
    """The owner of an application-wide bucket: every selling partner of one LWA client id."""

    application: str


@dataclass(frozen=True, slots=True)
class _BucketKey:
    """Which bucket: whose (one caller, or the whole application) and for which operation and method."""

    owner: CallerIdentity | _ApplicationWide
    operation: OperationKey


def _operation_key(identity: CallerIdentity, spec: OperationSpec) -> _BucketKey:
    """Return the key of the bucket of ``spec`` for ``identity``."""
    return _BucketKey(owner=identity, operation=spec.key)


# The number of buckets held from which the limiter drops the ones a new bucket would equal;
# after a sweep, twice as many as are left, so each sweep pays for itself.
_SWEEP_FROM = 1024


@dataclass(frozen=True, slots=True)
class _Held:
    """A bucket and the rate a new bucket under its key starts with."""

    bucket: TokenBucket
    planned_rate: float

    def is_like_new(self, *, now: float) -> bool:
        """Tell whether dropping the bucket changes nothing: it is full at its planned rate."""
        return self.bucket.rate == self.planned_rate and self.bucket.is_full(now=now)


class RateLimiter:
    """Holds the buckets of one process and makes callers wait for their turn."""

    def __init__(self, *, clock: Clock, sandbox: bool = False, policy: RatePolicy | None = None) -> None:
        """Create an empty limiter.

        Args:
            clock: Supplies monotonic time and sleeps.
            sandbox: Apply the sandbox limits instead of each operation's own.
            policy: How the process adjusts Amazon's numbers; None takes them as they are.
        """
        self._clock = clock
        self._sandbox = sandbox
        self._policy = policy if policy is not None else _AS_AMAZON_STATES
        # One bucket per caller and operation ever called; a bucket a new one would equal is
        # dropped from time to time, so a process serving many sellers does not grow for ever.
        self._buckets: dict[_BucketKey, _Held] = {}
        self._sweep_from = _SWEEP_FROM
        self._clamp_warned: set[OperationKey] = set()
        self._lock = threading.Lock()

    def _held(self, key: _BucketKey, *, rate: float, burst: int, now: float) -> _Held:
        """Return the bucket held under ``key``, or a full one of the planned ``rate`` and ``burst`` when none is."""
        held = self._buckets.get(key)
        return held if held is not None else _Held(TokenBucket.full(rate=rate, burst=burst, now=now), planned_rate=rate)

    def _keep(self, key: _BucketKey, held: _Held, bucket: TokenBucket, *, now: float) -> None:
        """Hold ``bucket`` under ``key``; a new key first drops the buckets a new one would equal, once many are held."""
        if key not in self._buckets and len(self._buckets) >= self._sweep_from:
            self._buckets = {kept: other for kept, other in self._buckets.items() if not other.is_like_new(now=now)}
            self._sweep_from = max(_SWEEP_FROM, 2 * len(self._buckets))
        self._buckets[key] = replace(held, bucket=bucket)

    def _override(self, spec: OperationSpec) -> RateOverride | None:
        return self._policy.override_for(spec.key)

    def _plan(self, spec: OperationSpec, override: RateOverride | None) -> tuple[float, int]:
        """The operation's rate and burst for this process: the override, the sandbox's or Amazon's, cut to the share."""
        if override is not None:
            return self._policy.scaled(rate=override.rate, burst=override.burst)
        if self._sandbox:
            return self._policy.scaled(rate=SANDBOX_RATE, burst=SANDBOX_BURST)
        return self._policy.scaled(rate=spec.rate_limit.rate, burst=spec.rate_limit.burst)

    def _application_plan(self, application_rate: float, override: RateOverride | None) -> tuple[float, int]:
        """The application-wide rate and burst for this process, cut to the share.

        Amazon names no application-wide burst, so it is the rate rounded up. An override raises
        both to its own rate and burst where they are lower, so one selling partner can use the
        whole usage plan the override states; it never lowers them, since the other selling
        partners of the application still count against Amazon's application-wide rate.
        """
        rate, burst = application_rate, max(1, math.ceil(application_rate))
        if override is not None:
            rate, burst = max(rate, override.rate), max(burst, override.burst)
        return self._policy.scaled(rate=rate, burst=burst)

    def _buckets_for(self, identity: CallerIdentity, spec: OperationSpec, now: float) -> dict[_BucketKey, _Held]:
        """The buckets a call of ``spec`` takes a token from: the operation's own first, then the application-wide one."""
        override = self._override(spec)
        rate, burst = self._plan(spec, override)
        own = _operation_key(identity, spec)
        buckets = {own: self._held(own, rate=rate, burst=burst, now=now)}
        application_rate = spec.rate_limit.application_rate
        if application_rate is not None and not self._sandbox:
            shared = _BucketKey(owner=_ApplicationWide(application=identity.application), operation=spec.key)
            shared_rate, shared_burst = self._application_plan(application_rate, override)
            buckets[shared] = self._held(shared, rate=shared_rate, burst=shared_burst, now=now)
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
        if not self._policy.enabled:
            return 0.0
        waited = 0.0
        while True:
            with self._lock:
                now = self._clock.monotonic()
                buckets = self._buckets_for(identity, spec, now)
                wait = max(held.bucket.available_in(now=now) for held in buckets.values())
                if wait <= 0:
                    for key, held in buckets.items():
                        self._keep(key, held, held.bucket.taken(now=now), now=now)
                    return waited
            if budget is not None:
                budget.allow_wait(wait, reason=f"the rate limiter's wait of {wait:g} seconds")
            self._clock.sleep(wait)
            waited += wait

    def give_back(self, identity: CallerIdentity, spec: OperationSpec) -> None:
        """Put back the tokens :meth:`acquire` took for a call that was then not sent.

        Args:
            identity: As for :meth:`acquire`.
            spec: The operation.
        """
        if not self._policy.enabled:
            return
        with self._lock:
            now = self._clock.monotonic()
            for key, held in self._buckets_for(identity, spec, now).items():
                self._keep(key, held, held.bucket.given_back(now=now), now=now)

    def observe_rate(self, identity: CallerIdentity, spec: OperationSpec, header: str | None) -> None:
        """Move the operation's bucket to the rate an answer header states, cut to the policy's share.

        Ignored in the sandbox and for an operation the policy overrides. A rate below
        :data:`MIN_OBSERVED_RATE` is raised to it, with one warning per operation.

        Args:
            identity: As for :meth:`acquire`.
            spec: The operation.
            header: The ``x-amzn-RateLimit-Limit`` value, or None.
        """
        rate = parse_rate_header(header)
        if rate is None or self._sandbox or self._override(spec) is not None:
            return
        with self._lock:
            if rate < MIN_OBSERVED_RATE:
                if spec.key not in self._clamp_warned:
                    self._clamp_warned.add(spec.key)
                    logger.warning("%s: x-amzn-RateLimit-Limit %r is below the floor; using %s requests per second", spec.key, rate, MIN_OBSERVED_RATE)
                rate = MIN_OBSERVED_RATE
            rate = self._policy.scaled(rate=rate, burst=spec.rate_limit.burst)[0]
            planned_rate, planned_burst = self._plan(spec, None)
            now = self._clock.monotonic()
            own = _operation_key(identity, spec)
            held = self._held(own, rate=planned_rate, burst=planned_burst, now=now)
            self._keep(own, held, held.bucket if held.bucket.rate == rate else held.bucket.with_rate(rate, now=now), now=now)

    def throttled(self, identity: CallerIdentity, spec: OperationSpec) -> None:
        """Empty the operation's bucket after a 429 answer.

        Args:
            identity: As for :meth:`acquire`.
            spec: The operation.
        """
        with self._lock:
            now = self._clock.monotonic()
            own = _operation_key(identity, spec)
            # Only the operation's own bucket: the application-wide one is shared by every seller.
            held = self._buckets_for(identity, spec, now)[own]
            self._keep(own, held, held.bucket.drained(now=now), now=now)

    def rate_of(self, identity: CallerIdentity, spec: OperationSpec) -> float | None:
        """Return the current rate of the operation's bucket, or None while none is held.

        None before the operation's first call, and again once its bucket was dropped: a full
        bucket at its planned rate is dropped when many are held, since a new one equals it.
        """
        with self._lock:
            held = self._buckets.get(_operation_key(identity, spec))
            return None if held is None else held.bucket.rate
