"""The token bucket Amazon describes for SP-API usage plans, as an immutable value.

Tokens are added at ``rate`` per second up to ``burst``; each request takes one; an empty
bucket means the request would be throttled (docs/systemdesign/sp-api-facts.md, section 4).
The bucket never reads a clock itself: every method takes ``now``, a monotonic time in
seconds, so tests drive it with any sequence of instants. Every change returns a new bucket, so
whoever holds buckets decides how they are shared (the rate limiter replaces them under its lock).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "OVERRIDE_METHODS",
    "OverrideKey",
    "RateLimitSpec",
    "RateOverride",
    "RatePolicy",
    "RateSource",
    "TokenBucket",
    "parse_override_key",
]

#: The HTTP methods an override key may name, in the upper case the generated operations use.
OVERRIDE_METHODS = frozenset({"GET", "PUT", "POST", "DELETE", "PATCH"})

# The generated package, a dot, Amazon's operationId (orders_v0.getOrder), and optionally a dot
# and a word for the HTTP method, checked against OVERRIDE_METHODS on its own so the refusal can
# name it.
_OVERRIDE_KEY = re.compile(r"(?P<api>[a-z][a-z0-9_]*)\.(?P<operation_id>[A-Za-z][A-Za-z0-9_]*)(?:\.(?P<method>[A-Za-z]+))?")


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
    if not isinstance(key, OverrideKey):
        raise TypeError(f"override key {key!r} is a {type(key).__name__}; pass an OverrideKey, for example parse_override_key({key!r})")


def _check_rate(rate: float) -> None:
    if not (math.isfinite(rate) and rate > 0):
        raise ValueError(f"rate must be a finite number of requests per second above 0, got {rate!r}")


def _check_burst(burst: int) -> None:
    if burst < 1:
        raise ValueError(f"burst must be at least 1, got {burst}")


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
        _check_burst(self.burst)


@dataclass(frozen=True, slots=True)
class OverrideKey:
    """Which operation an override applies to: every method of an operationId, or one of them.

    One model file can use an operationId twice (shippingV2 ``linkCarrierAccount`` is a PUT at 80
    requests per second and a POST at 5), so a key may name the method.

    Attributes:
        api: The generated package name, for example ``orders_v0``.
        operation_id: Amazon's operation id.
        method: The HTTP method in upper case, or None for every method of the operationId.

    Raises:
        ValueError: ``api`` or ``operation_id`` is empty, or ``method`` is outside
            :data:`OVERRIDE_METHODS` (in upper case), the rule :func:`parse_override_key` applies;
            the message names the key.

    Examples:
        >>> str(OverrideKey(api="shipping_v2", operation_id="linkCarrierAccount", method="POST"))
        'shipping_v2.linkCarrierAccount.POST'
        >>> OverrideKey(api="shipping_v2", operation_id="linkCarrierAccount", method="post")
        Traceback (most recent call last):
        ...
        ValueError: key 'shipping_v2.linkCarrierAccount.post' names the HTTP method 'post'; write one of DELETE, GET, PATCH, POST, PUT
    """

    api: str
    operation_id: str
    method: str | None = None

    def __post_init__(self) -> None:
        if not (self.api and self.operation_id):
            raise ValueError(f"an override key needs an api and an operation id, got {self.api!r} and {self.operation_id!r}")
        if self.method is not None and self.method not in OVERRIDE_METHODS:
            raise ValueError(f"key {str(self)!r} names the HTTP method {self.method!r}; write one of {', '.join(sorted(OVERRIDE_METHODS))}")

    def __str__(self) -> str:
        """Return the key as the configuration spells it."""
        plain = f"{self.api}.{self.operation_id}"
        return plain if self.method is None else f"{plain}.{self.method}"


def parse_override_key(text: str) -> OverrideKey:
    """Read an override key: ``<api>.<operationId>`` or ``<api>.<operationId>.<METHOD>``.

    Args:
        text: The key as the configuration spells it.

    Returns:
        The key.

    Raises:
        ValueError: ``text`` has neither form, or names a method outside :data:`OVERRIDE_METHODS`
            (in upper case); the message names the key.

    Examples:
        >>> parse_override_key("orders_v0.getOrder")
        OverrideKey(api='orders_v0', operation_id='getOrder', method=None)
        >>> parse_override_key("shipping_v2.linkCarrierAccount.post")
        Traceback (most recent call last):
        ...
        ValueError: key 'shipping_v2.linkCarrierAccount.post' names the HTTP method 'post'; write one of DELETE, GET, PATCH, POST, PUT
    """
    found = _OVERRIDE_KEY.fullmatch(text)
    if found is None:
        raise ValueError(
            f"key {text!r} is not <api>.<operationId> or <api>.<operationId>.<METHOD>, for example orders_v0.getOrder or shipping_v2.linkCarrierAccount.POST"
        )
    # The method is checked by OverrideKey itself, with the same message.
    return OverrideKey(api=found["api"], operation_id=found["operation_id"], method=found["method"])


@dataclass(frozen=True, slots=True)
class RatePolicy:
    """What the client-side rate limiter makes of Amazon's usage plans: ``[amazon.rate_limit]``.

    Attributes:
        enabled: Wait for a token before each call; off sends at once and leaves the pace to
            Amazon's 429 answers and the retries after them.
        share: The fraction of each rate this process uses, above 0 and at most 1: with N
            processes calling for one seller, ``1/N`` keeps them together within Amazon's rate.
        overrides: ``(OverrideKey, RateOverride)`` pairs, sorted by the key's text; an override
            replaces the operation's rate and burst (the sandbox's too), raises its
            application-wide rate and burst to its own where they are lower, before ``share``
            applies, and an answer's rate header no longer moves it. A key naming the method
            wins over one naming none.

    Raises:
        ValueError: ``share`` is not a number above 0 and at most 1, or a key repeats (one key
            without a method and one naming a method of the same operation are two keys).
        TypeError: A key is not an :class:`OverrideKey`; build one with :func:`parse_override_key`.

    Examples:
        >>> policy = RatePolicy(enabled=True, share=0.5, overrides=((parse_override_key("orders_v0.getOrder"), RateOverride(rate=4.0, burst=6)),))
        >>> policy.scaled(rate=2.0, burst=3)
        (1.0, 1)
        >>> policy.override_for(api="orders_v0", operation_id="getOrder", method="GET")
        RateOverride(rate=4.0, burst=6)
    """

    enabled: bool
    share: float
    overrides: tuple[tuple[OverrideKey, RateOverride], ...]

    def __post_init__(self) -> None:
        if not (math.isfinite(self.share) and 0 < self.share <= 1):
            raise ValueError(f"share must be above 0 and at most 1, got {self.share!r}")
        seen: set[OverrideKey] = set()
        for key, _ in self.overrides:
            _check_override_key(key)
            if key in seen:
                raise ValueError(f"override key {str(key)!r} appears twice; give each key one override")
            seen.add(key)

    def override_for(self, *, api: str, operation_id: str, method: str) -> RateOverride | None:
        """Return the override of one method of an operation: the one naming ``method``, else the one naming none, else None."""
        for wanted in (OverrideKey(api=api, operation_id=operation_id, method=method), OverrideKey(api=api, operation_id=operation_id)):
            found = next((override for key, override in self.overrides if key == wanted), None)
            if found is not None:
                return found
        return None

    def scaled(self, *, rate: float, burst: int) -> tuple[float, int]:
        """Return ``rate`` and ``burst`` cut to this process's share; the burst stays at least 1."""
        return rate * self.share, max(1, math.floor(burst * self.share))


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
