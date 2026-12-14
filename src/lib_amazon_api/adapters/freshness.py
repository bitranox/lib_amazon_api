"""When a held token is still good to send: the refresh margin both token providers keep.

The Login with Amazon access token and the Restricted Data Token are both replaced a margin
before they expire, so a token never runs out between the check and Amazon's answer.
"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from ..domain.credentials import AccessToken

__all__ = ["is_fresh", "refresh_margin_from"]


def refresh_margin_from(seconds: float) -> timedelta:
    """Return the refresh margin of ``seconds``.

    Args:
        seconds: Seconds before expiry from which a token counts as expired.

    Returns:
        The margin.

    Raises:
        ValueError: ``seconds`` is negative.

    Examples:
        >>> refresh_margin_from(60.0)
        datetime.timedelta(seconds=60)
        >>> refresh_margin_from(-1)
        Traceback (most recent call last):
        ...
        ValueError: refresh_margin must be 0 or more seconds, got -1
    """
    if seconds < 0:
        raise ValueError(f"refresh_margin must be 0 or more seconds, got {seconds!r}")
    return timedelta(seconds=seconds)


def is_fresh(token: AccessToken, *, now: datetime, margin: timedelta) -> bool:
    """Tell whether ``token`` is valid for more than ``margin`` after ``now``.

    Args:
        token: The held token.
        now: The current UTC time.
        margin: The refresh margin.

    Returns:
        True while the token may still be sent.

    Examples:
        >>> from datetime import UTC, datetime
        >>> from lib_amazon_api.domain import AccessToken
        >>> token = AccessToken(value="Atza|x", expires_at=datetime(2026, 1, 1, 1, tzinfo=UTC))
        >>> is_fresh(token, now=datetime(2026, 1, 1, 0, 58, tzinfo=UTC), margin=timedelta(seconds=60))
        True
        >>> is_fresh(token, now=datetime(2026, 1, 1, 0, 59, tzinfo=UTC), margin=timedelta(seconds=60))
        False
    """
    return token.expires_at - margin > now
