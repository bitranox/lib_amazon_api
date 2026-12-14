"""The HTTP sender: one httpx2 exchange under a hard deadline.

Implements :class:`~lib_amazon_api.application.ports.HttpSender`. The whole exchange (connect,
send, read every byte of the answer) runs inside :func:`~.deadline.call_with_deadline`, so the
caller waits at most ``timeout`` seconds whatever the peer does; inside an operation call whose
:class:`~.call_budget.CallBudget` has less left, at most that. The worker the caller stopped
waiting for stops reading at the next piece the peer sends and closes its connection, and no
answer is read past :data:`MAX_ANSWER_BYTES`. Redirects are not followed: an
SP-API or Login with Amazon answer never redirects, and following one would carry the access
token to another host.
"""

from __future__ import annotations

import threading
from concurrent.futures import TimeoutError as FuturesTimeoutError

import httpx2

from ..application.operations import HttpRequest, RawResponse
from ..domain.errors import NetworkError, RequestTimeoutError
from .call_budget import active_budget
from .deadline import call_with_deadline, validate_timeout

__all__ = ["MAX_ANSWER_BYTES", "HttpxSender", "network_error", "pooled_client", "request_failure"]

#: The most bytes of one answer the sender reads, after its content-encoding is undone: 32 MiB,
#: far above any SP-API or Login with Amazon JSON answer. A larger answer comes from a broken or
#: hostile peer and is refused before it fills the memory. Report and feed documents do not come
#: this way (they stream from the storage service, bounded by ``[amazon.documents]``).
MAX_ANSWER_BYTES = 32 * 1024 * 1024


class _AbandonedError(Exception):
    """The caller stopped waiting for this exchange; the worker stops reading."""


def _body(response: httpx2.Response, *, operation: str, abandoned: threading.Event) -> bytes:
    """Read the decoded answer piece by piece, at most :data:`MAX_ANSWER_BYTES`.

    Raises:
        NetworkError: The answer is larger than :data:`MAX_ANSWER_BYTES`.
        _AbandonedError: The caller's deadline passed: a peer that sends a byte now and then
            would otherwise keep this worker and its connection for the whole body.
    """
    pieces: list[bytes] = []
    size = 0
    # Each piece as it comes off the connection: a fixed piece size would wait for that many
    # bytes before the abandoned check runs.
    for piece in response.iter_bytes():
        if abandoned.is_set():
            raise _AbandonedError
        size += len(piece)
        if size > MAX_ANSWER_BYTES:
            raise NetworkError.unreadable_answer(operation=operation, reason=f"larger than {MAX_ANSWER_BYTES} bytes")
        pieces.append(piece)
    return b"".join(pieces)


def pooled_client(*, timeout: float, client: httpx2.Client | None) -> httpx2.Client:
    """Return ``client``, or a new httpx2 client with ``timeout`` per socket operation and no redirects.

    Args:
        timeout: Seconds each socket operation may take.
        client: The client a caller passed, or None.

    Returns:
        The client to send with.
    """
    return client if client is not None else httpx2.Client(timeout=timeout, follow_redirects=False)


def request_failure(exc: httpx2.RequestError, *, operation: str, timeout: float) -> RequestTimeoutError | NetworkError:
    """Return the library error for an httpx2 request failure: a timeout, or a network error.

    Args:
        exc: The failure.
        operation: The operation id named in the message.
        timeout: The deadline a timeout names.

    Returns:
        The error to raise.
    """
    if isinstance(exc, httpx2.TimeoutException):
        return RequestTimeoutError(operation=operation, timeout=timeout)
    return network_error(exc, operation=operation)


def network_error(exc: httpx2.RequestError, *, operation: str) -> NetworkError:
    """Return the NetworkError for an httpx2 request failure, worded by its cause.

    A DecodingError means an answer arrived whose ``content-encoding`` did not decode, so the
    request may have been carried out; every other request failure (a TransportError) ended
    before an answer arrived. Only the class name goes into the message, so nothing the request
    carried can reach it.

    Args:
        exc: The failure.
        operation: The operation id named in the message.

    Returns:
        The error to raise.
    """
    reason = type(exc).__name__
    if isinstance(exc, httpx2.DecodingError):
        return NetworkError.unreadable_answer(operation=operation, reason=reason)
    return NetworkError(operation=operation, reason=reason)


class HttpxSender:
    """Sends requests through one pooled httpx2 client.

    Attributes:
        timeout: The deadline of one exchange, in seconds.
    """

    def __init__(self, *, timeout: float, client: httpx2.Client | None = None) -> None:
        """Create the sender.

        Args:
            timeout: The deadline of one exchange, in seconds.
            client: The httpx2 client to use; by default one with the same timeout per socket
                operation and no redirects.

        Raises:
            TypeError: ``timeout`` is not a number.
            ValueError: ``timeout`` is not a finite positive number of at most 2147483 seconds.
        """
        self.timeout = validate_timeout(timeout)
        self._client = pooled_client(timeout=self.timeout, client=client)

    def close(self) -> None:
        """Close the pooled connections."""
        self._client.close()

    def send(self, request: HttpRequest, *, operation: str) -> RawResponse:
        """Send one request and read the whole answer, within the deadline.

        The deadline is :attr:`timeout`, or what the running call's budget has left when that
        is less.

        Args:
            request: The request.
            operation: The operation id (or ``lwa-token``), named in a timeout or network error.

        Returns:
            The answer, any status; header names in lower case.

        Raises:
            RequestTimeoutError: No complete answer within the deadline.
            lib_amazon_api.domain.errors.CallTimeoutError: The running call's budget is spent;
                nothing was sent.
            NetworkError: The connection failed, the answer's content-encoding did not decode,
                or the answer is larger than :data:`MAX_ANSWER_BYTES`.
        """
        budget = active_budget()
        timeout = self.timeout if budget is None else budget.exchange_timeout(self.timeout, operation=operation)

        abandoned = threading.Event()

        def exchange() -> RawResponse:
            # Streamed, so the size cap holds before the answer is in memory, and leaving the
            # block closes the connection when the worker stops early.
            with self._client.stream(
                request.method,
                request.url,
                params=list(request.query),
                headers=dict(request.headers),
                content=request.body,
            ) as response:
                return RawResponse(
                    status=response.status_code,
                    headers={name.lower(): value for name, value in response.headers.items()},
                    body=_body(response, operation=operation, abandoned=abandoned),
                )

        try:
            return call_with_deadline(exchange, timeout=timeout)
        except FuturesTimeoutError:
            abandoned.set()
            failure: Exception = RequestTimeoutError(operation=operation, timeout=timeout)
        except httpx2.RequestError as exc:
            # A timeout of a socket operation, a TransportError (ConnectError, ReadError ...) or a
            # DecodingError, an answer whose content-encoding does not decode, which is as
            # transient as a broken read.
            failure = request_failure(exc, operation=operation, timeout=timeout)
        raise failure
