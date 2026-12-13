"""The token bucket Amazon describes for SP-API usage plans, as a pure value-in, value-out type.

Tokens are added at ``rate`` per second up to ``burst``; each request takes one; an empty
bucket means the request would be throttled (docs/systemdesign/sp-api-facts.md, section 4).
The bucket never reads a clock itself: every method takes ``now``, a monotonic time in
seconds, so tests drive it with any sequence of instants.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "RateLimitSpec",
    "RateOverride",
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
        if self.burst < 1:
            raise ValueError(f"burst must be at least 1, got {self.burst}")
        if self.application_rate is not None:
            _check_rate(self.application_rate)


def _check_rate(rate: float) -> None:
    if not (math.isfinite(rate) and rate > 0):
        raise ValueError(f"rate must be a finite number of requests per second above 0, got {rate!r}")


@dataclass(frozen=True, slots=True)
class RateOverride:
    """A rate and burst the caller sets for one operation, in place of Amazon's.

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
        if self.burst < 1:
            raise ValueError(f"burst must be at least 1, got {self.burst}")


@dataclass(frozen=True, slots=True)
class RatePolicy:
    """What the client-side rate limiter makes of Amazon's usage plans: ``[amazon.rate_limit]``.

    Attributes:
        enabled: Wait for a token before each call; off sends at once and leaves the pace to
            Amazon's 429 answers and the retries after them.
        share: The fraction of each rate this process uses, above 0 and at most 1: with N
            processes calling for one seller, ``1/N`` keeps them together within Amazon's rate.
        overrides: ``(<api>.<operationId>, RateOverride)`` pairs, sorted by key; an override
            replaces the operation's rate and burst (the sandbox's too), raises its
            application-wide rate and burst to its own where they are lower, before ``share``
            applies, and an answer's rate header no longer moves it.

    Raises:
        ValueError: ``share`` is not a number above 0 and at most 1, or a key repeats.

    Examples:
        >>> policy = RatePolicy(enabled=True, share=0.5, overrides=(("orders_v0.getOrder", RateOverride(rate=4.0, burst=6)),))
        >>> policy.scaled(rate=2.0, burst=3)
        (1.0, 1)
        >>> policy.override_for(api="orders_v0", operation_id="getOrder")
        RateOverride(rate=4.0, burst=6)
    """

    enabled: bool
    share: float
    overrides: tuple[tuple[str, RateOverride], ...]

    def __post_init__(self) -> None:
        if not (math.isfinite(self.share) and 0 < self.share <= 1):
            raise ValueError(f"share must be above 0 and at most 1, got {self.share!r}")
        keys = [key for key, _ in self.overrides]
        if len(set(keys)) != len(keys):
            raise ValueError("an operation has more than one override")

    def override_for(self, *, api: str, operation_id: str) -> RateOverride | None:
        """Return the override of an operation, or None."""
        wanted = f"{api}.{operation_id}"
        return next((override for key, override in self.overrides if key == wanted), None)

    def scaled(self, *, rate: float, burst: int) -> tuple[float, int]:
        """Return ``rate`` and ``burst`` cut to this process's share; the burst stays at least 1."""
        return rate * self.share, max(1, math.floor(burst * self.share))


class TokenBucket:
    """One token bucket; starts full.

    Examples:
        >>> bucket = TokenBucket(rate=2.0, burst=2, now=0.0)
        >>> bucket.take(now=0.0), bucket.take(now=0.0)
        (0.0, 0.0)
        >>> bucket.take(now=0.0)
        0.5
        >>> bucket.take(now=0.5)
        0.0
    """

    __slots__ = ("_burst", "_rate", "_stamp", "_tokens")

    def __init__(self, *, rate: float, burst: int, now: float) -> None:
        """Create a full bucket.

        Args:
            rate: Tokens added per second.
            burst: Bucket capacity.
            now: The current monotonic time in seconds.

        Raises:
            ValueError: ``rate`` is not a finite positive number or ``burst`` is below 1.
        """
        _check_rate(rate)
        if burst < 1:
            raise ValueError(f"burst must be at least 1, got {burst}")
        self._rate = rate
        self._burst = burst
        self._tokens = float(burst)
        self._stamp = now

    @property
    def rate(self) -> float:
        """The current refill rate in tokens per second."""
        return self._rate

    @property
    def burst(self) -> int:
        """The bucket capacity."""
        return self._burst

    def _refill(self, now: float) -> None:
        elapsed = max(0.0, now - self._stamp)
        self._tokens = min(float(self._burst), self._tokens + elapsed * self._rate)
        self._stamp = max(self._stamp, now)

    def take(self, *, now: float) -> float:
        """Take one token if there is one.

        Args:
            now: The current monotonic time in seconds.

        Returns:
            0.0 when a token was taken; otherwise the seconds until one is available (nothing
            is taken then, so the caller waits and asks again).
        """
        self._refill(now)
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return 0.0
        return (1.0 - self._tokens) / self._rate

    def available_in(self, *, now: float) -> float:
        """Return the seconds until a token is available, without taking one.

        Args:
            now: The current monotonic time in seconds.

        Returns:
            0.0 when a token is available now.
        """
        self._refill(now)
        return 0.0 if self._tokens >= 1.0 else (1.0 - self._tokens) / self._rate

    def set_rate(self, rate: float, *, now: float) -> None:
        """Change the refill rate, keeping the tokens earned so far.

        Args:
            rate: The new rate in tokens per second.
            now: The current monotonic time in seconds.

        Raises:
            ValueError: ``rate`` is not a finite positive number.
        """
        _check_rate(rate)
        self._refill(now)
        self._rate = rate

    def drain(self, *, now: float) -> None:
        """Empty the bucket, as after a throttled (429) answer.

        Args:
            now: The current monotonic time in seconds.
        """
        self._refill(now)
        self._tokens = 0.0
