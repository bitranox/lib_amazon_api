"""What one SP-API operation is and what one call of it sends and receives.

The generated clients describe each operation with an :class:`OperationSpec` and hand an
:class:`OperationRequest` to a transport (:class:`~lib_amazon_api.application.ports.OperationTransport`),
which answers with a :class:`RawResponse`. The transport, not the generated code, owns tokens,
rate limits, retries and the deadline.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from http import HTTPMethod
from typing import TYPE_CHECKING

from ..domain.operation_key import OperationKey, check_http_method

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..domain.rate_limit import RateLimitSpec

__all__ = [
    "IDEMPOTENT_METHODS",
    "HttpRequest",
    "OperationRequest",
    "OperationSpec",
    "RawResponse",
]

#: HTTP methods a retry may repeat after a server error; POST and PATCH are retried on 429 only.
IDEMPOTENT_METHODS = frozenset({HTTPMethod.GET, HTTPMethod.HEAD, HTTPMethod.OPTIONS, HTTPMethod.PUT, HTTPMethod.DELETE})


@dataclass(frozen=True, slots=True)
class OperationSpec:
    """The static description of one SP-API operation, written by the generator.

    Attributes:
        api: The generated package name, for example ``catalog_items_2022_04_01``.
        operation_id: Amazon's operation id, for example ``getCatalogItem``.
        method: The HTTP method.
        path: The path template, for example ``/catalog/2022-04-01/items/{asin}``.
        rate_limit: The effective usage plan.
        deprecated: True when the model marks the operation ``deprecated``.
        sandbox_only: True when the model marks it ``x-amzn-api-sandbox-only``.
        accept: The ``accept`` header: the media types the model says the operation produces
            (``application/hal+json`` for Messaging v1 and Solicitations).
    """

    api: str
    operation_id: str
    method: HTTPMethod
    path: str
    rate_limit: RateLimitSpec
    deprecated: bool = False
    sandbox_only: bool = False
    accept: str = "application/json"

    def __post_init__(self) -> None:
        check_http_method(self.method, what=f"operation '{self.api}.{self.operation_id}'")

    @property
    def idempotent(self) -> bool:
        """True when repeating the request cannot change the outcome (GET, PUT, DELETE ...)."""
        return self.method in IDEMPOTENT_METHODS

    @property
    def key(self) -> OperationKey:
        """The operation with its method, unique across every generated client (``str()`` gives ``<api>.<operation_id>.<method>``).

        The method is part of the key because one model file can use an operationId twice
        (:mod:`lib_amazon_api.domain.operation_key`), and each method needs its own bucket.
        """
        return OperationKey(api=self.api, operation_id=self.operation_id, method=self.method)


@dataclass(frozen=True, slots=True)
class OperationRequest:
    """One call of an operation, with every value already encoded as text or bytes.

    Attributes:
        spec: The operation.
        path: The path with every placeholder filled in and escaped.
        query: Query parameters in order; a ``multi`` array parameter repeats its name.
        headers: Operation header parameters (the transport adds its own headers).
        body: The JSON request body, or None.
    """

    spec: OperationSpec
    path: str
    query: tuple[tuple[str, str], ...] = ()
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    body: bytes | None = None


@dataclass(frozen=True, slots=True)
class HttpRequest:
    """One HTTP request as the transport hands it to the sender.

    Attributes:
        method: The HTTP method.
        url: The absolute URL without the query string.
        headers: Every request header.
        body: The body, or None.
        query: Query parameters in order.
    """

    method: HTTPMethod
    url: str
    headers: Mapping[str, str] = field(default_factory=dict[str, str])
    body: bytes | None = None
    query: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        check_http_method(self.method, what="an HTTP request")


@dataclass(frozen=True, slots=True)
class RawResponse:
    """An HTTP answer as received.

    Attributes:
        status: The HTTP status.
        headers: Response headers, names in lower case.
        body: The raw body.
    """

    status: int
    headers: Mapping[str, str]
    body: bytes

    def header(self, name: str) -> str | None:
        """Return a header value by case-insensitive name, or None.

        Args:
            name: The header name in any case.

        Returns:
            The value, or None when the header is absent.
        """
        return self.headers.get(name.lower())
