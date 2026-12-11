"""Typed errors raised by the Selling Partner API client.

Every error the library raises for a call that was built and then failed derives from
:class:`AmazonApiError`, so a caller can catch them all at once or tell them apart:

- :class:`AuthenticationError`: Login with Amazon refused the credentials, or the SP-API
  answered 401 or 403.
- :class:`ApiError`: the SP-API answered with any other error status; carries the status and
  Amazon's ``errors`` list.
- :class:`ThrottledError`: the SP-API kept answering 429 until the retry budget ran out.
- :class:`RequestTimeoutError`: no complete answer arrived within the per-call deadline.
- :class:`CallTimeoutError`: a :class:`RequestTimeoutError` raised when the whole call, its
  waits and retries included, would overrun ``[amazon.http] call_timeout``.
- :class:`NetworkError`: the connection failed before an answer arrived.

Input refused before anything is sent is not an :class:`AmazonApiError`:
:class:`ParameterValueError` (a ``ValueError``) is a parameter value that cannot be sent as given,
and its subclass :class:`RequestLimitError` a value outside a limit Amazon's model declares.

No message carries an access token, a refresh token or a client secret: messages are built
only from the status, the operation name and the error codes and messages Amazon returned.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "AmazonApiError",
    "ApiError",
    "ApiErrorDetail",
    "AuthenticationError",
    "CallTimeoutError",
    "DocumentError",
    "NetworkError",
    "ParameterValueError",
    "RequestLimitError",
    "RequestTimeoutError",
    "SandboxOnlyOperationError",
    "ThrottledError",
]


class ParameterValueError(ValueError):
    """A parameter value cannot be sent as given.

    A naive datetime, a path value that would name another resource, a comma-separated list
    value that holds a comma, or a value outside a limit the model declares
    (:class:`RequestLimitError`).

    Raised before anything is sent; it is a ``ValueError``, not an :class:`AmazonApiError`.

    Examples:
        >>> issubclass(ParameterValueError, ValueError), issubclass(ParameterValueError, AmazonApiError)
        (True, False)
    """


class RequestLimitError(ParameterValueError):
    """A request value is outside a limit Amazon's model declares for it; nothing was sent.

    The limits are the model's ``minItems``, ``maxItems``, ``minLength``, ``maxLength``,
    ``minimum``, ``maximum`` (each possibly exclusive) and ``pattern``, on a path, query or header
    parameter or on a field of a request body. The message names the operation, the parameter or
    field and the limit, never the value: it may be a secret.

    Attributes:
        operation: The operation id.
        field: The parameter (its wire name, quoted) or the field (``<Model>.<field>``, with an
            item index such as ``[2]`` when an item of a list breaks the limit).
        limit: The model's keyword and bound, for example ``maxLength 40``.

    Examples:
        >>> error = RequestLimitError(operation="createInboundPlan", field="CreateInboundPlanRequest.name",
        ...                           limit="maxLength 40", requirement="be at most 40 characters long")
        >>> str(error)
        'createInboundPlan: CreateInboundPlanRequest.name must be at most 40 characters long (maxLength 40 in the model)'
        >>> isinstance(error, ParameterValueError), isinstance(error, ValueError)
        (True, True)
    """

    def __init__(self, *, operation: str, field: str, limit: str, requirement: str) -> None:
        super().__init__(f"{operation}: {field} must {requirement} ({limit} in the model)")
        self.operation = operation
        self.field = field
        self.limit = limit


@dataclass(frozen=True, slots=True)
class ApiErrorDetail:
    """One entry of the ``errors`` list in an SP-API error response.

    Attributes:
        code: Amazon's error code, for example ``InvalidInput``.
        message: The human-readable message.
        details: Additional details, when Amazon sends them.

    Examples:
        >>> ApiErrorDetail(code="InvalidInput", message="bad asin").code
        'InvalidInput'
    """

    code: str
    message: str
    details: str | None = None


def _describe(errors: tuple[ApiErrorDetail, ...]) -> str:
    """Render the first error of a list for an exception message."""
    if not errors:
        return "no error details"
    first = errors[0]
    more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"{first.code}: {first.message}{more}"


class AmazonApiError(Exception):
    """Base class of every error the client raises for a failed call."""


class AuthenticationError(AmazonApiError):
    """The credentials were refused, by Login with Amazon or by the SP-API (401, 403).

    Attributes:
        status: The HTTP status, or None when no response arrived.
        errors: Amazon's error entries, empty when the answer carried none.
        operation: The refused operation id, ``lwa-token`` for a Login with Amazon request, or
            None when not known.

    Examples:
        >>> str(AuthenticationError("token request refused", status=400))
        'token request refused'
    """

    def __init__(self, message: str, *, status: int | None = None, errors: tuple[ApiErrorDetail, ...] = (), operation: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.errors = errors
        self.operation = operation


class ApiError(AmazonApiError):
    """The SP-API answered an operation with an error status.

    Attributes:
        status: The HTTP status.
        operation: The operation id, for example ``getCatalogItem``.
        errors: Amazon's ``errors`` list, parsed.
        request_id: The ``x-amzn-RequestId`` response header, when present.

    Examples:
        >>> err = ApiError(status=400, operation="getCatalogItem", errors=(ApiErrorDetail("InvalidInput", "bad asin"),))
        >>> str(err)
        'getCatalogItem answered HTTP 400: InvalidInput: bad asin'
    """

    def __init__(
        self,
        *,
        status: int,
        operation: str,
        errors: tuple[ApiErrorDetail, ...] = (),
        request_id: str | None = None,
    ) -> None:
        super().__init__(f"{operation} answered HTTP {status}: {_describe(errors)}")
        self.status = status
        self.operation = operation
        self.errors = errors
        self.request_id = request_id


class DocumentError(AmazonApiError):
    """A feed or report document could not be moved or decoded.

    Raised when the presigned URL is missing or not allowed, the storage service answers with
    an error status, the content is compressed in a way the library does not know, or the
    compressed content is damaged or cut short.

    Attributes:
        status: The storage service's HTTP status, or None when the failure is not an answer.

    Examples:
        >>> str(DocumentError("the report document is compressed with ZSTD, which is not supported"))
        'the report document is compressed with ZSTD, which is not supported'
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class SandboxOnlyOperationError(AmazonApiError):
    """A sandbox-only operation was called through a transport for production; nothing was sent.

    Amazon marks some operations ``x-amzn-api-sandbox-only`` (test-data helpers such as
    ``createSandboxShipment``); they succeed only against a sandbox endpoint.

    Attributes:
        operation: The operation id.

    Examples:
        >>> str(SandboxOnlyOperationError(operation="createSandboxShipment"))
        'createSandboxShipment is sandbox-only: call it through a transport built with sandbox = true'
    """

    def __init__(self, *, operation: str) -> None:
        super().__init__(f"{operation} is sandbox-only: call it through a transport built with sandbox = true")
        self.operation = operation


class ThrottledError(ApiError):
    """The SP-API kept answering 429 (throttled) until the retry budget was spent.

    Attributes:
        attempts: How many requests were sent, the first one included.
    """

    def __init__(
        self,
        *,
        operation: str,
        attempts: int,
        errors: tuple[ApiErrorDetail, ...] = (),
        request_id: str | None = None,
    ) -> None:
        super().__init__(status=429, operation=operation, errors=errors, request_id=request_id)
        self.attempts = attempts


class RequestTimeoutError(AmazonApiError, TimeoutError):
    """No complete answer arrived within the per-call deadline.

    It is also a builtin :class:`TimeoutError`, so ``except TimeoutError`` catches it.

    Attributes:
        operation: The operation id, or ``token`` for a Login with Amazon request.
        timeout: The deadline in seconds.

    Examples:
        >>> isinstance(RequestTimeoutError(operation="getCatalogItem", timeout=5.0), TimeoutError)
        True
    """

    def __init__(self, *, operation: str, timeout: float) -> None:
        super().__init__(f"{operation} got no complete answer within {timeout:g} seconds")
        self.operation = operation
        self.timeout = timeout


class CallTimeoutError(RequestTimeoutError):
    """The whole call would overrun its budget, so it stopped before the next wait or exchange.

    One call of a generated method may wait for the rate limiter, fetch tokens, send several
    times and sleep between retries; ``[amazon.http] call_timeout`` bounds all of it. The call
    stops as soon as the next wait would reach the end of the budget, without sleeping first.
    When a failure was about to be retried, that failure is the ``__cause__``.

    Attributes:
        operation: The operation id.
        timeout: The budget in seconds.
        reason: What would have overrun it.

    Examples:
        >>> error = CallTimeoutError(operation="getCatalogItem", timeout=600.0, reason="the 30 second backoff before retry 4")
        >>> str(error)
        'getCatalogItem stopped within its call budget of 600 seconds: the 30 second backoff before retry 4 would overrun it'
        >>> isinstance(error, RequestTimeoutError), isinstance(error, TimeoutError)
        (True, True)
    """

    def __init__(self, *, operation: str, timeout: float, reason: str) -> None:
        super().__init__(operation=operation, timeout=timeout)
        self.args = (f"{operation} stopped within its call budget of {timeout:g} seconds: {reason} would overrun it",)
        self.reason = reason


class NetworkError(AmazonApiError, ConnectionError):
    """The connection failed (refused, reset, TLS or DNS failure) before an answer arrived.

    It is also a builtin :class:`ConnectionError` (an :class:`OSError`).

    Attributes:
        operation: The operation id, or ``token`` for a Login with Amazon request.

    Examples:
        >>> isinstance(NetworkError(operation="getCatalogItem", reason="connection refused"), OSError)
        True
    """

    def __init__(self, *, operation: str, reason: str) -> None:
        super().__init__(f"{operation} failed before an answer arrived: {reason}")
        self.operation = operation
