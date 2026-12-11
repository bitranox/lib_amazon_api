"""The real clock behind the :class:`~lib_amazon_api.application.ports.Clock` port."""

from __future__ import annotations

import time
from datetime import UTC, datetime

__all__ = ["SystemClock"]


class SystemClock:
    """Monotonic time, UTC wall time and sleeping, from the operating system.

    Examples:
        >>> clock = SystemClock()
        >>> clock.now().tzinfo is UTC
        True
        >>> clock.monotonic() <= clock.monotonic()
        True
    """

    def monotonic(self) -> float:
        """Return :func:`time.monotonic`."""
        return time.monotonic()

    def now(self) -> datetime:
        """Return the current time in UTC."""
        return datetime.now(UTC)

    def sleep(self, seconds: float) -> None:
        """Sleep ``seconds`` (nothing for zero or less)."""
        if seconds > 0:
            time.sleep(seconds)
