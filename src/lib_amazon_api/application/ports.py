"""Ports: the contracts the generated clients and the transport depend on.

Adapters in :mod:`lib_amazon_api.adapters` implement them; tests substitute their own
implementations at these seams (a fake clock, a local HTTP server behind the real sender).

Protocols:
    - :class:`Clock`: monotonic time, wall time and sleeping.
    - :class:`OperationTransport`: send one operation call and return its raw answer.
    - :class:`AccessTokenSource`: hand out a valid LWA access token.
    - :class:`TokenCache`: key-value store for access tokens across processes.
    - :class:`HttpSender`: one HTTP request under a deadline.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Mapping
    from datetime import datetime

    from ..domain.credentials import AccessToken
    from .operations import OperationRequest, RawResponse

__all__ = [
    "AccessTokenSource",
    "Clock",
    "HttpSender",
    "OperationTransport",
    "TokenCache",
]


class Clock(Protocol):
    """Time as the transport sees it; tests inject a fake one."""

    def monotonic(self) -> float:
        """Return a monotonic time in seconds (for rate limits and backoff)."""
        ...

    def now(self) -> datetime:
        """Return the current timezone-aware UTC time (for token expiry and ``x-amz-date``)."""
        ...

    def sleep(self, seconds: float) -> None:
        """Block the calling thread for ``seconds``."""
        ...


class OperationTransport(Protocol):
    """Sends one operation call; the generated clients call only this."""

    def call(self, request: OperationRequest) -> RawResponse:
        """Send ``request`` and return a successful (2xx) answer.

        Args:
            request: The encoded call.

        Returns:
            The 2xx answer.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Any failure, typed.
        """
        ...


class AccessTokenSource(Protocol):
    """Hands out the access token for the next request."""

    def access_token(self) -> AccessToken:
        """Return a token valid for at least the refresh margin."""
        ...

    def invalidate(self) -> None:
        """Forget the current token, so the next call obtains a new one."""
        ...


class TokenCache(Protocol):
    """Stores serialized tokens by key; a miss or any storage failure returns None."""

    def get(self, key: str) -> str | None:
        """Return the stored value, or None."""
        ...

    def set(self, key: str, value: str) -> None:
        """Store ``value`` under ``key``."""
        ...

    def delete(self, key: str) -> None:
        """Remove ``key`` if present."""
        ...


class HttpSender(Protocol):
    """Performs one HTTP exchange and returns its answer, whatever the status."""

    def send(
        self,
        *,
        method: str,
        url: str,
        headers: Mapping[str, str],
        body: bytes | None,
        query: tuple[tuple[str, str], ...] = (),
    ) -> RawResponse:
        """Send one request and read the whole answer.

        Args:
            method: HTTP method.
            url: Absolute URL without the query string.
            headers: Request headers.
            body: Request body, or None.
            query: Query parameters in order.

        Returns:
            The answer, any status.

        Raises:
            lib_amazon_api.domain.errors.RequestTimeoutError: No complete answer in time.
            OSError: The connection failed.
        """
        ...
