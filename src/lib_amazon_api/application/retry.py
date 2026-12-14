"""How often and how patiently a failed request is retried: counts and equal-jitter backoff.

A pure value: the SP-API transport retries a throttled or failed operation call by it, and the
document helpers retry a failed transfer by their own policy of the same type.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

__all__ = ["RetryPolicy"]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How often and how patiently throttled and failed calls are retried.

    Attributes:
        max_retries: Retries after the first attempt (0 sends once).
        backoff_base: Seconds of the first backoff step.
        backoff_cap: Longest backoff step, in seconds.
        jitter: Returns a number in [0, 1) that spreads each wait; tests pass a fixed one.

    Examples:
        >>> RetryPolicy(max_retries=3, backoff_base=1.0, backoff_cap=4.0).step(3)
        4.0
        >>> RetryPolicy(max_retries=3, backoff_base=1.0, backoff_cap=4.0, jitter=lambda: 0.5).wait(2)
        1.5
    """

    max_retries: int
    backoff_base: float
    backoff_cap: float
    jitter: Callable[[], float] = field(default=random.random, compare=False)

    def __post_init__(self) -> None:
        if self.max_retries < 0:
            raise ValueError(f"max_retries must be 0 or more, got {self.max_retries}")
        if not 0 < self.backoff_base <= self.backoff_cap:
            raise ValueError("backoff_base must be above 0 and at most backoff_cap")

    def step(self, retry: int) -> float:
        """Return the full backoff step before retry ``retry`` (1-based), before jitter."""
        return min(self.backoff_cap, self.backoff_base * 2 ** (retry - 1))

    def wait(self, retry: int) -> float:
        """Return the wait before retry ``retry`` (1-based): half the step plus a random share of the other half."""
        step = self.step(retry)
        return step / 2 + self.jitter() * step / 2
