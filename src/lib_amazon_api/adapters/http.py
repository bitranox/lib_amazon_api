"""The HTTP sender: one httpx2 exchange under a hard deadline.

Implements :class:`~lib_amazon_api.application.ports.HttpSender`. The whole exchange (connect,
send, read every byte of the answer) runs inside :func:`~.deadline.call_with_deadline`, so the
caller waits at most ``timeout`` seconds whatever the peer does; inside an operation call whose
:class:`~.call_budget.CallBudget` has less left, at most that. Redirects are not followed: an
SP-API or Login with Amazon answer never redirects, and following one would carry the access
token to another host.
"""

from __future__ import annotations

from concurrent.futures import TimeoutError as FuturesTimeoutError

import httpx2

from ..application.operations import HttpRequest, RawResponse
from ..domain.errors import NetworkError, RequestTimeoutError
from .call_budget import active_budget
from .deadline import call_with_deadline, validate_timeout

__all__ = ["HttpxSender", "network_error"]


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
        self._client = client if client is not None else httpx2.Client(timeout=self.timeout, follow_redirects=False)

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
            NetworkError: The connection failed, or the answer's content-encoding did not decode.
        """
        budget = active_budget()
        timeout = self.timeout if budget is None else budget.exchange_timeout(self.timeout, operation=operation)

        def exchange() -> RawResponse:
            response = self._client.request(
                request.method,
                request.url,
                params=list(request.query),
                headers=dict(request.headers),
                content=request.body,
            )
            return RawResponse(
                status=response.status_code,
                headers={name.lower(): value for name, value in response.headers.items()},
                body=response.content,
            )

        try:
            return call_with_deadline(exchange, timeout)
        except (FuturesTimeoutError, httpx2.TimeoutException):
            failure: Exception = RequestTimeoutError(operation=operation, timeout=timeout)
        except httpx2.RequestError as exc:
            # Every other request failure: a TransportError (ConnectError, ReadError ...) and a
            # DecodingError, an answer whose content-encoding does not decode, which is as
            # transient as a broken read.
            failure = network_error(exc, operation=operation)
        raise failure
