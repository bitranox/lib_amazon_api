"""Ports: the contracts the generated clients and the transport depend on.

Adapters in :mod:`lib_amazon_api.adapters` implement them; tests substitute their own
implementations at these seams (a fake clock, a local HTTP server behind the real sender).

Protocols:
    - :class:`Clock`: monotonic time, wall time and sleeping.
    - :class:`OperationTransport`: send one operation call and return its raw answer.
    - :class:`AccessTokenSource`: hand out a valid LWA access token.
    - :class:`TokenCache`: key-value store for access tokens across processes.
    - :class:`HttpSender`: one HTTP request under a deadline.
    - :class:`RestrictedTokenSource`: the Restricted Data Token for a restricted operation.
    - :class:`RestrictedTokenIssuer`: request a new Restricted Data Token.
    - :class:`DocumentTransfer`: move a feed or report document to or from its presigned URL.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator
    from datetime import datetime

    from ..domain.credentials import AccessToken
    from ..domain.restricted import RestrictedResource
    from .operations import HttpRequest, OperationRequest, OperationSpec, RawResponse

__all__ = [
    "DOCUMENT_PIECE_SIZE",
    "AccessTokenSource",
    "Clock",
    "DocumentTransfer",
    "HttpSender",
    "OperationTransport",
    "RestrictedTokenIssuer",
    "RestrictedTokenSource",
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

    def can_renew(self, refused: AccessToken) -> bool:
        """Tell whether a refusal of ``refused`` is worth renewing the token for.

        Returns:
            True when, after :meth:`invalidate`, the next :meth:`access_token` hands out another
            token (a new one, or one already in its place); False when renewing cannot help
            (``refused`` was itself obtained after a refusal) and the call should not be sent again.
        """
        ...

    def invalidate(self, refused: AccessToken) -> None:
        """Drop ``refused``, the token the SP-API refused, so the next call obtains another one.

        A token :meth:`can_renew` answers False for is kept.
        """
        ...

    def close(self) -> None:
        """Release the connections used to obtain tokens."""
        ...


class TokenCache(Protocol):
    """Stores serialized tokens by key; a miss or any storage failure returns None."""

    def get(self, key: str) -> str | None:
        """Return the stored value, or None."""
        ...

    def set(self, key: str, *, value: str, stale: Callable[[str], bool]) -> None:
        """Store ``value`` under ``key``, dropping every other entry for which ``stale(value)`` is True.

        ``stale`` names the entries nobody can use any more (an expired or damaged token), so a
        store shared by many keys holds the live ones only, not every key it was ever given.
        """
        ...

    def delete(self, key: str, *, holding: Callable[[str], bool] | None = None) -> None:
        """Remove ``key`` if present; with ``holding``, only while ``holding(stored value)`` is True."""
        ...


class HttpSender(Protocol):
    """Performs one HTTP exchange and returns its answer, whatever the status.

    The whole-call budget (``[amazon.http] call_timeout``) is not a parameter: it reaches a
    sender through a context variable, because the token requests behind the other ports send
    through a sender too, without the operation call in their signature. An implementation must
    bound each exchange by its own deadline AND by what is left of the running call's budget,
    read from ``lib_amazon_api.adapters.call_budget.active_budget()`` (``exchange_timeout``),
    and raise ``RequestTimeoutError`` when the shorter one passes. A sender that reads only its
    own deadline lets one exchange run past the call's budget; the transport checks the budget
    only between exchanges. ``HttpxSender`` does both.
    """

    def close(self) -> None:
        """Release the pooled connections."""
        ...

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        """Send one request and read the whole answer.

        Args:
            request: The request.
            operation: The operation id (or ``lwa-token``), named in a timeout or network error.

        Returns:
            The answer, any status.

        Raises:
            lib_amazon_api.domain.errors.RequestTimeoutError: No complete answer within the
                sender's deadline or the rest of the running call's budget.
            lib_amazon_api.domain.errors.NetworkError: The connection failed, or the answer's
                content-encoding did not decode.
        """
        ...


class RestrictedTokenSource(Protocol):
    """Hands out the Restricted Data Token a restricted operation is sent with."""

    def token_for(self, spec: OperationSpec, *, path: str) -> AccessToken | None:
        """Return the RDT for ``spec``, or None to send the call with the LWA access token.

        Args:
            spec: The operation.
            path: The concrete path of this call; the token of an operation Amazon issues one
                only for a specific path (Reports getReportDocument) is requested for it.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Requesting a new RDT failed.
        """
        ...

    def invalidate(self, spec: OperationSpec, *, path: str, refused: AccessToken) -> None:
        """Forget the RDT of ``spec`` for the call to ``path`` while it is ``refused``, so the next call requests a new one.

        A token another caller already put in its place stays.
        """
        ...


class RestrictedTokenIssuer(Protocol):
    """Requests one Restricted Data Token from the Tokens API."""

    def issue(self, resource: RestrictedResource, *, operation: str) -> AccessToken:
        """Request an RDT for ``resource``.

        Args:
            resource: The method, path and personal data the token is for.
            operation: The operation the caller called, which the token is for; a refusal names it.

        Returns:
            The token and the moment it expires.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: The request failed.
        """
        ...


#: The largest piece, in bytes, in which document content is read, decompressed and handed on.
DOCUMENT_PIECE_SIZE = 64 * 1024


class DocumentTransfer(Protocol):
    """Moves document content to and from a presigned storage URL, piece by piece.

    A presigned URL carries its own authorization; nothing else (no SP-API token) is sent to it.
    A download yields pieces of at most :data:`DOCUMENT_PIECE_SIZE` bytes.
    """

    def upload(self, url: str, *, content_type: str, chunks: Iterable[bytes], size: int) -> None:
        """PUT ``size`` bytes, read from ``chunks``, to ``url``.

        Args:
            url: The presigned URL.
            content_type: The ``content-type`` the URL was created for.
            chunks: The content, piece by piece; together exactly ``size`` bytes.
            size: The content length (the storage service refuses a body without one).

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: The upload failed.
        """
        ...

    def download(self, url: str, *, start: int = 0, on_content_type: Callable[[str | None], None] | None = None) -> Iterator[bytes]:
        """GET ``url`` and yield its content as received, from byte ``start`` on, piece by piece.

        Args:
            url: The presigned URL.
            start: The first byte to yield; above 0 when a failed download continues. The
                document helpers pass it only when it is above 0, so a transfer written before
                it existed still downloads, but cannot continue one.
            on_content_type: Called once, after the storage service accepted the request and
                before the first piece, with its ``content-type`` header as sent, or None when
                the answer has none. It is how a caller learns the content's charset, which only
                the storage service's answer carries.

        Yields:
            The content as stored (still compressed when it was stored compressed), without
            its first ``start`` bytes.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: The download failed.
        """
        ...
