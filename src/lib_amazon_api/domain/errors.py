"""Typed errors raised by the Selling Partner API client.

Every error the library raises for a call that was built and then failed derives from
:class:`AmazonApiError`, so a caller can catch them all at once or tell them apart:

- :class:`AuthenticationError`: Login with Amazon refused the credentials, the SP-API refused a
  call with 401 or 403 twice (the second time with a fresh token), the Tokens API refused a
  Restricted Data Token with 401 or 403 twice, or a token answer could not be used (status 200):
  a lifetime that is not above zero or longer than one day, no token, or a Restricted Data Token
  that is not printable ASCII.
- :class:`ApiError`: the SP-API answered with any other error status; carries the status and
  Amazon's ``errors`` list.
- :class:`ThrottledError`: an :class:`ApiError`; the SP-API or Login with Amazon kept answering
  429 until the retries ran out.
- :class:`RequestTimeoutError`: no complete answer arrived within one exchange's deadline
  (``[amazon.http] request_timeout``, or ``lwa_timeout`` for a Login with Amazon request).
- :class:`CallTimeoutError`: a :class:`RequestTimeoutError` raised when the whole call, its
  waits and retries included, would overrun ``[amazon.http] call_timeout``.
- :class:`NetworkError`: the connection failed before an answer arrived, or the answer's
  ``content-encoding`` did not decode (the request may then have been carried out), or the answer
  was larger than the sender reads (not transient: never sent again).
- :class:`UnexpectedResponseError`: a 2xx answer did not fit the operation's response model
  (a date that names no time, a value of the wrong type, NaN or a number past a double's range),
  or is not UTF-8 JSON; raised by the generated method.
- :class:`SandboxOnlyOperationError`: a sandbox-only operation was called through a transport for
  production; nothing was sent.
- :class:`DocumentError`: a feed or report document, or a notification, could not be moved,
  decoded or read into its model.

Input refused before anything is sent is not an :class:`AmazonApiError`:
:class:`ParameterValueError` (a ``ValueError``) is a parameter value that cannot be sent as given,
and its subclass :class:`RequestLimitError` a value outside a limit Amazon's model declares.

No message carries an access token, a refresh token or a client secret: messages are built
only from the status, the operation name and the error codes and messages Amazon returned, and a
word in Amazon's text shaped like a token or a client secret is replaced with ``***``. Text from
an answer (Amazon's error codes and messages, a JSON key named in a validation problem) reaches a
message through :func:`shown_text`: token-shaped words hidden, its control characters escaped, its
length capped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "SHOWN_PROBLEMS",
    "TOKENS_OPERATION",
    "AmazonApiError",
    "ApiError",
    "ApiErrorDetail",
    "AuthenticationError",
    "CallTimeoutError",
    "DocumentError",
    "LimitKeyword",
    "NetworkError",
    "ParameterValueError",
    "RequestLimitError",
    "RequestTimeoutError",
    "SandboxOnlyOperationError",
    "ThrottledError",
    "UnexpectedResponseError",
    "problem_line",
    "shown_text",
]

#: How many characters of one piece of outside text (an error code or message Amazon sent, a JSON
#: key from an answer) a message keeps. Amazon's documented messages are a sentence or two; the cap
#: is a guard against an answer that is not, so one exception cannot fill a log.
_SHOWN_TEXT_CHARACTERS = 500

#: Words shaped like a Login with Amazon access token (``Atza|``), refresh token (``Atzr|``),
#: Restricted Data Token (``Atz.sprdt|``) or client secret (``amzn1.oa2-cs.v1.``). Amazon's error
#: text is not expected to echo one, but an exception message ends up in logs and CLI output.
_SECRET_SHAPES = re.compile(r"(?:Atza\||Atzr\||Atz\.sprdt\||amzn1\.oa2-cs\.v1\.)[^\s\"',;]*")


def shown_text(text: str) -> str:
    r"""Return outside text fit for an exception message: printable, one line, bounded in length, no secrets.

    A library user logs ``str(error)``; a line break in Amazon's text would forge a log line, and a
    terminal escape or a right-to-left override would act on the terminal that shows the log. Each
    non-printable character becomes a ``\uXXXX`` escape (``\UXXXXXXXX`` past the BMP), as the
    CLI's JSON output writes it, and text past :data:`_SHOWN_TEXT_CHARACTERS` characters is cut. A
    word shaped like a token or a client secret becomes ``***`` first: every piece of outside text
    reaches a message through here, so none can carry one.

    Args:
        text: Text the library did not write: from an answer, a header or a JSON key.

    Returns:
        The text to put into a message.

    Examples:
        >>> shown_text("bad asin\r\nINFO forged\x1b[2J")
        'bad asin\\u000d\\u000aINFO forged\\u001b[2J'
        >>> shown_text("x" * 502).endswith("x... (cut from 502 characters)")
        True
        >>> shown_text("refresh token Atzr|IwEB-x is revoked")
        'refresh token *** is revoked'
    """
    hidden = _SECRET_SHAPES.sub("***", text)
    kept = hidden[:_SHOWN_TEXT_CHARACTERS]
    escaped = "".join(char if char.isprintable() else _escape(char) for char in kept)
    return f"{escaped}... (cut from {len(hidden)} characters)" if len(hidden) > len(kept) else escaped


#: The last code point a four-digit ``\\u`` escape can name; one past it needs ``\\U`` and eight digits.
_LAST_FOUR_DIGIT_CODE = 0xFFFF


def _escape(char: str) -> str:
    code = ord(char)
    return f"\\u{code:04x}" if code <= _LAST_FOUR_DIGIT_CODE else f"\\U{code:08x}"


#: How many validation problems a refusal names (an UnexpectedResponseError, a document or
#: notification the reader refused); the rest are counted.
SHOWN_PROBLEMS = 3


def problem_line(location: Sequence[str | int], *, message: str, empty: str) -> str:
    """Render one validation problem as ``<location joined with dots>: <message>``.

    The one rendering of a pydantic refusal the response decoder, the document and notification
    readers and the settings share; each passes the problem's ``loc`` and ``msg``, never its input,
    which may be personal data or a secret. A location part can be a JSON key from the answer, so
    each part and the message pass through :func:`shown_text`.

    Args:
        location: Where the problem is: the field names and item indexes from the outside in.
        message: What is wrong.
        empty: What stands for the location when it is empty (the whole value).

    Returns:
        The line.

    Examples:
        >>> problem_line(("items", 2, "asin"), message="Field required", empty="<body>")
        'items.2.asin: Field required'
        >>> problem_line((), message="Input should be a valid list", empty="<body>")
        '<body>: Input should be a valid list'
    """
    where = ".".join(shown_text(str(part)) for part in location) or empty
    return f"{where}: {shown_text(message)}"


class ParameterValueError(ValueError):
    """A parameter value cannot be sent as given.

    A naive datetime, a NaN or infinite number, a header value that is not printable ASCII, a
    path value that would name another resource, a comma-separated list value that holds a comma,
    or a value outside a limit the model declares (:class:`RequestLimitError`).

    Raised before anything is sent; it is a ``ValueError``, not an :class:`AmazonApiError`.

    Examples:
        >>> issubclass(ParameterValueError, ValueError), issubclass(ParameterValueError, AmazonApiError)
        (True, False)
    """


class LimitKeyword(StrEnum):
    """A JSON Schema keyword that limits a request value, as Amazon's model names it.

    Examples:
        >>> LimitKeyword("maxLength") is LimitKeyword.MAX_LENGTH
        True
    """

    MIN_ITEMS = "minItems"
    MAX_ITEMS = "maxItems"
    UNIQUE_ITEMS = "uniqueItems"
    MIN_LENGTH = "minLength"
    MAX_LENGTH = "maxLength"
    MINIMUM = "minimum"
    MAXIMUM = "maximum"
    EXCLUSIVE_MINIMUM = "exclusiveMinimum"
    EXCLUSIVE_MAXIMUM = "exclusiveMaximum"
    MULTIPLE_OF = "multipleOf"
    PATTERN = "pattern"
    MIN_PROPERTIES = "minProperties"


class RequestLimitError(ParameterValueError):
    """A request value is outside a limit Amazon's model declares for it; nothing was sent.

    The limits are the model's ``minItems``, ``maxItems``, ``uniqueItems``, ``minLength``,
    ``maxLength``, ``minimum``, ``maximum`` (each possibly exclusive), ``multipleOf`` and
    ``pattern``, on a path, query or header parameter or on a field of a request body. The message names the operation, the parameter or
    field and the limit, never the value: it may be a secret.

    Attributes:
        operation: The operation id.
        field: The parameter (its wire name, quoted) or the field (``<Model>.<field>``, with an
            item index such as ``[2]`` when an item of a list breaks the limit or repeats an
            earlier one).
        keyword: The model's keyword the value breaks.
        bound: The keyword's value in the model: a count or length (``int``), a number, the
            pattern text, or ``True`` for ``uniqueItems``.

    Examples:
        >>> error = RequestLimitError(operation="createInboundPlan", field="CreateInboundPlanRequest.name",
        ...                           keyword=LimitKeyword.MAX_LENGTH, bound=40, requirement="be at most 40 characters long")
        >>> str(error)
        'createInboundPlan: CreateInboundPlanRequest.name must be at most 40 characters long (maxLength 40 in the model)'
        >>> error.keyword is LimitKeyword.MAX_LENGTH, error.bound
        (True, 40)
        >>> isinstance(error, ParameterValueError), isinstance(error, ValueError)
        (True, True)
    """

    def __init__(self, *, operation: str, field: str, keyword: LimitKeyword, bound: bool | float | str, requirement: str) -> None:
        # A bool is the model's JSON ``true``; an int is also a float to the type checker.
        shown = ("true" if bound else "false") if isinstance(bound, bool) else str(bound)
        super().__init__(f"{operation}: {field} must {requirement} ({keyword.value} {shown} in the model)")
        self.operation = operation
        self.field = field
        self.keyword = keyword
        self.bound = bound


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


#: Why the SP-API may refuse a call twice, the second time with a fresh token. Amazon answers 403
#: "Access to requested resource is denied." for each of them (measured against the hosted sandbox
#: for the last two; docs/systemdesign/sp-api-facts.md, section 6), so the message names them all.
_REFUSAL_CAUSES = (
    "the application lacks a role this operation needs, the API is not served on this region's host, "
    "or a grantless operation was called with a seller's refresh token"
)


#: The Tokens API operation that issues Restricted Data Tokens; the ``operation`` its refusals carry.
TOKENS_OPERATION = "createRestrictedDataToken"

#: Why the Tokens API may refuse a Restricted Data Token with 401 or 403 twice. Amazon's Tokens API
#: page (tokens-api.md, "Required roles (need at least one)") lists the roles createRestrictedDataToken
#: needs; a missing role for the personal data itself is answered with 400 (below), so it is not named.
_RDT_DENIED_CAUSES = "possible cause, which the answer does not confirm: the application holds none of the roles the Tokens API requires"

#: Why the Tokens API may answer 400 for a Restricted Data Token, as measured against production
#: (each with the message Amazon sent, which the end of the error repeats).
_RDT_INVALID_CAUSES = (
    "possible causes, which Amazon's answer tells apart: the application lacks the role for one of the data elements "
    "asked for ('Application does not have access to one or more requested data elements'), or the Tokens API issues "
    "no token for this path ('Invalid or unsupported document ID found', answered for the document of a report that "
    "holds no personal data)"
)

#: The settings that send restricted calls without a Restricted Data Token. Their defaults live in
#: the configuration, which this layer cannot read, so the text names none of them.
_RDT_SETTINGS = (
    "[amazon.restricted_data] enabled = false sends every restricted call with the access token, without the personal "
    "data; data_elements = [] does that for Orders v0 getOrders, getOrder and getOrderItems only, and "
    "report_documents = false for Reports getReportDocument"
)


def _restricted_refusal(*, operation: str, resource: str, refusal: str, causes: str, errors: tuple[ApiErrorDetail, ...]) -> str:
    return (
        f"{operation} needs a Restricted Data Token for {resource}, and {TOKENS_OPERATION} refused it with {refusal}; "
        f"{causes}. {_RDT_SETTINGS}. Amazon's answer: {_describe(errors)}"
    )


def _refusal_tail(errors: tuple[ApiErrorDetail, ...]) -> str:
    """Return the end both SP-API refusal messages share: the possible causes and Amazon's answer."""
    return f"possible causes, which the answer does not tell apart: {_REFUSAL_CAUSES}. Amazon's answer: {_describe(errors)}"


def _describe(errors: tuple[ApiErrorDetail, ...]) -> str:
    """Render the first error of a list for an exception message.

    The code and the message pass through :func:`shown_text`: Amazon's text is outside text, so
    token-shaped words are hidden and the rest escaped and cut.

    Examples:
        >>> _describe((ApiErrorDetail("Unauthorized", "token Atza|abc expired"),))
        'Unauthorized: token *** expired'
        >>> _describe(())
        'no error details'
    """
    if not errors:
        return "no error details"
    first = errors[0]
    more = f" (+{len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"{shown_text(first.code)}: {shown_text(first.message)}{more}"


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

    @classmethod
    def refused_twice(cls, *, operation: str, status: int, errors: tuple[ApiErrorDetail, ...]) -> AuthenticationError:
        """The SP-API refused a call twice, the second time with a freshly fetched token.

        The message names the possible causes without picking one (Amazon's answer does not tell
        them apart) and ends with Amazon's first error code and message, token-shaped words hidden.

        Args:
            operation: The refused operation id.
            status: The HTTP status of the second refusal (401 or 403).
            errors: Amazon's error entries of the second refusal.

        Returns:
            The error to raise.

        Examples:
            >>> denied = (ApiErrorDetail("Unauthorized", "Access to requested resource is denied."),)
            >>> message = str(AuthenticationError.refused_twice(operation="listAccounts", status=403, errors=denied))
            >>> message.split("; ")[0]
            'listAccounts answered HTTP 403 twice, the second time with a fresh token'
            >>> message.split(". Amazon's answer: ")[1]
            'Unauthorized: Access to requested resource is denied.'
        """
        message = f"{operation} answered HTTP {status} twice, the second time with a fresh token; {_refusal_tail(errors)}"
        return cls(message, status=status, errors=errors, operation=operation)

    @classmethod
    def refused_again(cls, *, operation: str, status: int, errors: tuple[ApiErrorDetail, ...]) -> AuthenticationError:
        """The SP-API refused a call made with a token that was itself fetched after an earlier refusal.

        Such a token is as fresh as Login with Amazon makes them, so another one would be refused
        alike; it is kept, and the call is not sent again.

        Args:
            operation: The refused operation id.
            status: The HTTP status (401 or 403).
            errors: Amazon's error entries.

        Returns:
            The error to raise.

        Examples:
            >>> denied = (ApiErrorDetail("Unauthorized", "Access to requested resource is denied."),)
            >>> str(AuthenticationError.refused_again(operation="listAccounts", status=403, errors=denied)).split("; ")[0]
            'listAccounts answered HTTP 403 with a token fetched after an earlier refusal, so a new token would not change the answer'
        """
        message = (
            f"{operation} answered HTTP {status} with a token fetched after an earlier refusal, so a new token would not change the answer; "
            f"{_refusal_tail(errors)}"
        )
        return cls(message, status=status, errors=errors, operation=operation)

    @classmethod
    def restricted_token_refused(cls, refusal: AuthenticationError, *, operation: str, resource: str) -> AuthenticationError:
        """The Tokens API refused a Restricted Data Token (401 or 403) with a fresh access token.

        The message names the operation the caller called and what its token was asked for, the
        possible cause, the settings that send the call without a token, and ends with Amazon's
        first error code and message, token-shaped words hidden. ``status``, ``errors`` and
        ``operation`` (``createRestrictedDataToken``) are the refusal's.

        Args:
            refusal: The Tokens API call, refused with a fresh access token.
            operation: The operation the caller called, for example ``getOrders``.
            resource: What the token was asked for, for example ``GET /orders/v0/orders with buyerInfo``.

        Returns:
            The error to raise.

        Examples:
            >>> denied = AuthenticationError("x", status=403, errors=(ApiErrorDetail("Unauthorized", "Access to requested resource is denied."),),
            ...                              operation="createRestrictedDataToken")
            >>> error = AuthenticationError.restricted_token_refused(denied, operation="getOrder", resource="GET /orders/v0/orders/{orderId}")
            >>> print(str(error).split("; ")[0])
            getOrder needs a Restricted Data Token for GET /orders/v0/orders/{orderId}, and createRestrictedDataToken
            refused it with HTTP 403, also with a fresh token
            >>> str(error).split(". Amazon's answer: ")[1], error.status, error.operation
            ('Unauthorized: Access to requested resource is denied.', 403, 'createRestrictedDataToken')
        """
        message = _restricted_refusal(
            operation=operation,
            resource=resource,
            refusal=f"HTTP {refusal.status}, also with a fresh token",
            causes=_RDT_DENIED_CAUSES,
            errors=refusal.errors,
        )
        return cls(message, status=refusal.status, errors=refusal.errors, operation=refusal.operation)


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

    @classmethod
    def restricted_token_refused(cls, refusal: ApiError, *, operation: str, resource: str) -> ApiError:
        """The Tokens API answered 400 to a Restricted Data Token request.

        The message names the operation the caller called and what its token was asked for, the
        measured causes, the settings that send the call without a token, and ends with Amazon's
        first error code and message, token-shaped words hidden. ``status``, ``operation``
        (``createRestrictedDataToken``), ``errors`` and ``request_id`` are the refusal's.

        Args:
            refusal: The Tokens API's error.
            operation: The operation the caller called, for example ``getOrders``.
            resource: What the token was asked for, for example ``GET /orders/v0/orders with buyerInfo``.

        Returns:
            The error to raise.

        Examples:
            >>> invalid = ApiError(status=400, operation="createRestrictedDataToken",
            ...                    errors=(ApiErrorDetail("InvalidInput", "Application does not have access to one or more requested data elements"),))
            >>> error = ApiError.restricted_token_refused(invalid, operation="getOrders", resource="GET /orders/v0/orders with buyerInfo")
            >>> print(str(error).split("; ")[0])
            getOrders needs a Restricted Data Token for GET /orders/v0/orders with buyerInfo, and createRestrictedDataToken
            refused it with HTTP 400
            >>> str(error).split(". Amazon's answer: ")[1], error.status, error.operation
            ('InvalidInput: Application does not have access to one or more requested data elements', 400, 'createRestrictedDataToken')
        """
        error = cls(status=refusal.status, operation=refusal.operation, errors=refusal.errors, request_id=refusal.request_id)
        error.args = (
            _restricted_refusal(operation=operation, resource=resource, refusal=f"HTTP {refusal.status}", causes=_RDT_INVALID_CAUSES, errors=refusal.errors),
        )
        return error


class DocumentError(AmazonApiError):
    """A feed or report document, or a notification, could not be moved, decoded or read into its model.

    Raised when the presigned URL is missing or not allowed, the storage service answers with
    an error status, the content is compressed in a way the library does not know, or the
    compressed content is damaged or cut short; and when a JSON document or a notification is
    not valid JSON, is longer than its limit, is in a charset the reader cannot read, or does
    not fit its model.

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


class UnexpectedResponseError(AmazonApiError):
    """A 2xx answer did not match the operation's response model.

    Answers are read leniently (a missing required field is None, an unknown field or enum value
    is kept), so this is left for a value the model cannot hold at all: a date-time that names no
    time, such as the impossible ``2024-02-30``, or a value of the wrong JSON type.

    Attributes:
        operation: The operation id.
        problems: One ``<field>: <reason>`` line per validation error (input values left out).

    Examples:
        >>> error = UnexpectedResponseError(operation="getItemReviewTrends", problems=("endDate: Input should be a valid datetime",))
        >>> str(error)
        'getItemReviewTrends answered with a body that does not match its model: endDate: Input should be a valid datetime'
        >>> isinstance(error, AmazonApiError)
        True
    """

    def __init__(self, *, operation: str, problems: tuple[str, ...]) -> None:
        hidden = len(problems) - SHOWN_PROBLEMS
        shown = "; ".join(problems[:SHOWN_PROBLEMS]) + (f" (+{hidden} more)" if hidden > 0 else "")
        super().__init__(f"{operation} answered with a body that does not match its model: {shown}")
        self.operation = operation
        self.problems = problems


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
    """No complete answer arrived within one exchange's deadline.

    It is also a builtin :class:`TimeoutError`, so ``except TimeoutError`` catches it.

    Attributes:
        operation: The operation id, or ``lwa-token`` for a Login with Amazon request.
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
    """The connection failed (refused, reset, TLS or DNS failure) before an answer arrived, or the answer could not be read.

    An answer whose ``content-encoding`` does not decode counts as unread: it is as transient as
    a connection dropped mid-read, and retried the same way. Its message, built by
    :meth:`unreadable_answer`, says that an answer arrived, because the request may then have
    been carried out. An answer larger than the sender reads (:meth:`oversized_answer`) is not
    transient: the same request gets the same answer, so it is never sent again.

    It is also a builtin :class:`ConnectionError` (an :class:`OSError`).

    Attributes:
        operation: The operation id, or ``lwa-token`` for a Login with Amazon request.
        transient: True when sending the request again may succeed (every cause but an
            oversized answer); the transport retries only a transient one.

    Examples:
        >>> str(NetworkError(operation="getCatalogItem", reason="ConnectError"))
        'getCatalogItem failed before an answer arrived: ConnectError'
        >>> isinstance(NetworkError(operation="getCatalogItem", reason="connection refused"), OSError)
        True
    """

    def __init__(self, *, operation: str, reason: str) -> None:
        super().__init__(f"{operation} failed before an answer arrived: {reason}")
        self.operation = operation
        self.transient = True

    @classmethod
    def oversized_answer(cls, *, operation: str, limit: int) -> NetworkError:
        """Return the error for an answer larger than the sender reads; not transient.

        Args:
            operation: The operation id, or ``lwa-token``.
            limit: The most bytes the sender reads of one answer, once decoded.

        Returns:
            A NetworkError with ``transient`` False, whose message says the answer arrived and
            the request may have been carried out.

        Examples:
            >>> error = NetworkError.oversized_answer(operation="getThing", limit=1024)
            >>> str(error), error.transient
            ('getThing got an answer larger than 1024 bytes, which was not read; the request may have been carried out', False)
        """
        error = cls(operation=operation, reason="oversized answer")
        error.args = (f"{operation} got an answer larger than {limit} bytes, which was not read; the request may have been carried out",)
        error.transient = False
        return error

    @classmethod
    def unreadable_answer(cls, *, operation: str, reason: str) -> NetworkError:
        """Return the error for an answer that arrived but whose content-encoding did not decode.

        Args:
            operation: The operation id, or ``lwa-token``.
            reason: Why the answer could not be read (the failure's class name).

        Returns:
            A NetworkError whose message says the answer arrived and the request may have been
            carried out.

        Examples:
            >>> str(NetworkError.unreadable_answer(operation="createThing", reason="DecodingError"))
            'createThing got an answer that could not be read (DecodingError); the request may have been carried out'
        """
        error = cls(operation=operation, reason=reason)
        error.args = (f"{operation} got an answer that could not be read ({reason}); the request may have been carried out",)
        return error
