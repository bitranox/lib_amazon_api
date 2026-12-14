"""The token bucket Amazon describes for SP-API usage plans, as an immutable value.

Tokens are added at ``rate`` per second up to ``burst``; each request takes one; an empty
bucket means the request would be throttled (docs/systemdesign/sp-api-facts.md, section 4).
The bucket never reads a clock itself: every method takes ``now``, a monotonic time in
seconds, so tests drive it with any sequence of instants. Every change returns a new bucket, so
whoever holds buckets decides how they are shared (the rate limiter replaces them under its lock).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from .operation_key import OperationKey, check_override_method

__all__ = [
    "RateLimitSpec",
    "RatePlan",
    "RatePolicy",
    "RateSource",
    "TokenBucket",
]


class RateSource(StrEnum):
    """Where an operation's rate and burst come from."""

    #: The usage-plan table in the operation's description in Amazon's model file.
    MODEL = "model"
    #: The generator's hand-kept override table (a per-API rate-limit page), which wins.
    OVERRIDE = "override"
    #: Neither states a rate; the generator's conservative default applies.
    DEFAULT = "default"


@dataclass(frozen=True, slots=True)
class RateLimitSpec:
    """The effective usage plan of one operation.

    Attributes:
        rate: Requests per second per selling partner and application pair.
        burst: Bucket size of that pair.
        source: Where rate and burst come from.
        application_rate: Requests per second across all selling partners of the application,
            when a rate-limit page names one; None otherwise.

    Examples:
        >>> RateLimitSpec(rate=2.0, burst=2, source=RateSource.MODEL).application_rate is None
        True
    """

    rate: float
    burst: int
    source: RateSource
    application_rate: float | None = None

    def __post_init__(self) -> None:
        _check_rate(self.rate)
        _check_burst(self.burst)
        if self.application_rate is not None:
            _check_rate(self.application_rate)


def _check_override_key(key: object) -> None:
    # The pairs are typed, but a caller without a type checker (or one written for the text keys
    # of 0.1.1) can still pass a str, which would never match an operation; refuse it instead.
    if not isinstance(key, OperationKey):
        raise TypeError(f"override key {key!r} is a {type(key).__name__}; pass an OperationKey, for example parse_operation_key({key!r})")
    check_override_method(key)


def _check_rate(rate: float) -> None:
    if not (math.isfinite(rate) and rate > 0):
        raise ValueError(f"rate must be a finite number of requests per second above 0, got {rate!r}")


def _check_burst(burst: int) -> None:
    if burst < 1:
        raise ValueError(f"burst must be at least 1, got {burst}")


@dataclass(frozen=True, slots=True)
class RatePlan:
    """A rate and burst: one an override sets for an operation in place of Amazon's, or the pace kept after the share.

    Attributes:
        rate: Requests per second per selling partner and application pair.
        burst: Bucket size of that pair.

    Raises:
        ValueError: ``rate`` is not a finite number above 0, or ``burst`` is below 1.
    """

    rate: float
    burst: int

    def __post_init__(self) -> None:
        _check_rate(self.rate)
        _check_burst(self.burst)


@dataclass(frozen=True, slots=True)
class RatePolicy:
    """What the client-side rate limiter makes of Amazon's usage plans: ``[amazon.rate_limit]``.

    Attributes:
        enabled: Wait for a token before each call; off sends at once and leaves the pace to
            Amazon's 429 answers and the retries after them.
        share: The fraction of each rate this process uses, above 0 and at most 1: with N
            processes calling for one seller, ``1/N`` keeps them together within Amazon's rate.
        overrides: ``(OperationKey, RatePlan)`` pairs, sorted by the key's text; an override
            replaces the operation's rate and burst (the sandbox's too), raises its
            application-wide rate and burst to its own where they are lower, before ``share``
            applies, and an answer's rate header no longer moves it. A key naming the method
            wins over one naming none.

    Raises:
        ValueError: ``share`` is not a number above 0 and at most 1, a key repeats (one key
            without a method and one naming a method of the same operation are two keys), or a
            key names a method outside :data:`~lib_amazon_api.domain.operation_key.OVERRIDE_METHODS`.
        TypeError: A key is not an :class:`~lib_amazon_api.domain.operation_key.OperationKey`; build one with
            :func:`~lib_amazon_api.domain.operation_key.parse_operation_key`.

    Examples:
        >>> from lib_amazon_api.domain.operation_key import parse_operation_key
        >>> policy = RatePolicy(enabled=True, share=0.5, overrides=((parse_operation_key("orders_v0.getOrder"), RatePlan(rate=4.0, burst=6)),))
        >>> policy.scaled(RatePlan(rate=2.0, burst=3))
        RatePlan(rate=1.0, burst=1)
        >>> policy.override_for(parse_operation_key("orders_v0.getOrder.GET"))
        RatePlan(rate=4.0, burst=6)
    """

    enabled: bool
    share: float
    overrides: tuple[tuple[OperationKey, RatePlan], ...]

    def __post_init__(self) -> None:
        if not (math.isfinite(self.share) and 0 < self.share <= 1):
            raise ValueError(f"share must be above 0 and at most 1, got {self.share!r}")
        seen: set[OperationKey] = set()
        for key, _ in self.overrides:
            _check_override_key(key)
            if key in seen:
                raise ValueError(f"override key {str(key)!r} appears twice; give each key one override")
            seen.add(key)

    def override_for(self, key: OperationKey) -> RatePlan | None:
        """Return the override of the operation ``key`` names: the one naming its method, else the one naming none, else None."""
        for wanted in (key, key.without_method()):
            found = next((override for key, override in self.overrides if key == wanted), None)
            if found is not None:
                return found
        return None

    def scaled(self, plan: RatePlan) -> RatePlan:
        """Return ``plan`` cut to this process's share; the burst stays at least 1."""
        return RatePlan(rate=plan.rate * self.share, burst=max(1, math.floor(plan.burst * self.share)))


@dataclass(frozen=True, slots=True)
class TokenBucket:
    """One token bucket at one instant, as a value: each change returns a new bucket.

    Attributes:
        rate: Tokens added per second.
        burst: Bucket capacity.
        tokens: Tokens held at ``stamp``, 0 to ``burst``.
        stamp: The monotonic time, in seconds, ``tokens`` was counted at.

    Raises:
        ValueError: ``rate`` is not a finite positive number, ``burst`` is below 1, or
            ``tokens`` is outside 0 to ``burst``.

    Examples:
        >>> bucket = TokenBucket.full(rate=2.0, burst=2, now=0.0)
        >>> bucket = bucket.taken(now=0.0).taken(now=0.0)
        >>> bucket.available_in(now=0.0)
        0.5
        >>> bucket.available_in(now=0.5)
        0.0
    """

    rate: float
    burst: int
    tokens: float
    stamp: float

    def __post_init__(self) -> None:
        _check_rate(self.rate)
        _check_burst(self.burst)
        if not 0 <= self.tokens <= self.burst:
            raise ValueError(f"tokens must be 0 to the burst {self.burst}, got {self.tokens!r}")

    @classmethod
    def full(cls, *, rate: float, burst: int, now: float) -> TokenBucket:
        """Return a full bucket.

        Args:
            rate: Tokens added per second.
            burst: Bucket capacity.
            now: The current monotonic time in seconds.

        Raises:
            ValueError: ``rate`` is not a finite positive number or ``burst`` is below 1.
        """
        return cls(rate=rate, burst=burst, tokens=float(burst), stamp=now)

    def _refilled(self, now: float) -> TokenBucket:
        # A clock that goes backwards adds nothing and does not move the stamp back.
        elapsed = max(0.0, now - self.stamp)
        tokens = min(float(self.burst), self.tokens + elapsed * self.rate)
        return TokenBucket(rate=self.rate, burst=self.burst, tokens=tokens, stamp=max(self.stamp, now))

    def available_in(self, *, now: float) -> float:
        """Return the seconds until a token is available; 0.0 when one is available now.

        Args:
            now: The current monotonic time in seconds.
        """
        tokens = self._refilled(now).tokens
        return 0.0 if tokens >= 1.0 else (1.0 - tokens) / self.rate

    def is_full(self, *, now: float) -> bool:
        """Tell whether the bucket holds its whole burst at ``now``, as a new bucket does.

        Args:
            now: The current monotonic time in seconds.
        """
        return self._refilled(now).tokens >= self.burst

    def taken(self, *, now: float) -> TokenBucket:
        """Return the bucket with one token taken.

        Args:
            now: The current monotonic time in seconds.

        Raises:
            ValueError: No token is available at ``now`` (:meth:`available_in` is above 0).
        """
        refilled = self._refilled(now)
        if refilled.tokens < 1.0:
            raise ValueError(f"no token is available for {(1.0 - refilled.tokens) / self.rate:g} more seconds")
        return TokenBucket(rate=self.rate, burst=self.burst, tokens=refilled.tokens - 1.0, stamp=refilled.stamp)

    def with_rate(self, rate: float, *, now: float) -> TokenBucket:
        """Return the bucket refilling at ``rate`` from ``now`` on, with the tokens earned so far.

        Args:
            rate: The new rate in tokens per second.
            now: The current monotonic time in seconds.

        Raises:
            ValueError: ``rate`` is not a finite positive number.
        """
        refilled = self._refilled(now)
        return TokenBucket(rate=rate, burst=self.burst, tokens=refilled.tokens, stamp=refilled.stamp)

    def given_back(self, *, now: float) -> TokenBucket:
        """Return the bucket with one token put back, never above ``burst``: a call taken for was not sent.

        Args:
            now: The current monotonic time in seconds.
        """
        refilled = self._refilled(now)
        return TokenBucket(rate=self.rate, burst=self.burst, tokens=min(float(self.burst), refilled.tokens + 1.0), stamp=refilled.stamp)

    def drained(self, *, now: float) -> TokenBucket:
        """Return the bucket emptied, as after a throttled (429) answer.

        Args:
            now: The current monotonic time in seconds.
        """
        return TokenBucket(rate=self.rate, burst=self.burst, tokens=0.0, stamp=max(self.stamp, now))
