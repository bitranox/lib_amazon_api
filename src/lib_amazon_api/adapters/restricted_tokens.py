"""Restricted Data Tokens: requested when a restricted operation is called, kept until near expiry.

:class:`RestrictedDataTokenProvider` implements
:class:`~lib_amazon_api.application.ports.RestrictedTokenSource`. For an operation in
:data:`~lib_amazon_api.domain.restricted.RESTRICTED_OPERATIONS` it requests one token for the
operation's method and path TEMPLATE (``/orders/v0/orders/{orderId}``), so a single token serves
every order, shipment or purchase order of that operation; the Tokens API allows one request per
second, which per-order tokens would exhaust at once. Each token is kept per resource until the
refresh margin before its expiry.

Reports getReportDocument is the exception (``[amazon.restricted_data] report_documents``):
Amazon issues its token only for a specific path, so it is requested for the concrete document
path of each call and not kept; a document is usually fetched once, and keeping one token per
document would grow with every document fetched. When the Tokens API answers 400
"Invalid or unsupported document ID found" (measured for a report that holds no personal data),
the call goes with the access token and a WARNING is logged.
"""

from __future__ import annotations

import logging
import threading
from datetime import timedelta
from typing import TYPE_CHECKING

from ..domain.errors import ApiError, AuthenticationError
from ..domain.restricted import DataElement, RestrictedOperation, RestrictedResource, is_unsupported_document, restricted_operation
from .wire import is_header_token

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..application.operations import OperationSpec
    from ..application.ports import Clock, RestrictedTokenIssuer
    from ..domain.credentials import AccessToken

__all__ = ["RestrictedDataTokenProvider"]

logger = logging.getLogger(__name__)

#: The Tokens API operation, named in the WARNING.
_TOKENS_OPERATION = "createRestrictedDataToken"
_HTTP_BAD_REQUEST = 400
_HTTP_OK = 200


def _sendable(token: AccessToken) -> AccessToken:
    """Return ``token`` when it can go into the ``x-amz-access-token`` header.

    Raises:
        AuthenticationError: The token is not printable ASCII text; sent, it would fail with a
            UnicodeEncodeError on every call.
    """
    if not is_header_token(token.value):
        raise AuthenticationError(f"{_TOKENS_OPERATION} answered a restrictedDataToken that is not printable ASCII text", status=_HTTP_OK)
    return token


class RestrictedDataTokenProvider:
    """Hands out the Restricted Data Token of each restricted operation.

    Thread-safe: concurrent callers of one operation share one token, and at most one of them
    requests a new one. Each resource has its own lock, so a request for one operation's token
    never holds up a caller of another operation whose token is valid.
    """

    def __init__(
        self,
        *,
        issuer: RestrictedTokenIssuer,
        clock: Clock,
        data_elements: Iterable[DataElement],
        refresh_margin: float,
        report_documents: bool,
    ) -> None:
        """Create the provider.

        Args:
            issuer: Requests a token from the Tokens API.
            clock: Supplies the current time.
            data_elements: The personal data requested for Orders v0 getOrders, getOrder and
                getOrderItems; empty sends those three with the LWA token (no personal data).
            refresh_margin: Seconds before expiry from which a token counts as expired.
            report_documents: Fetch a token for the operations that need one only for some
                resources (Reports getReportDocument, for a report that holds personal data)
                too; off sends them with the LWA token.

        Raises:
            ValueError: ``refresh_margin`` is negative.
        """
        if refresh_margin < 0:
            raise ValueError(f"refresh_margin must be 0 or more seconds, got {refresh_margin!r}")
        self._issuer = issuer
        self._clock = clock
        self._elements = tuple(dict.fromkeys(data_elements))
        self._margin = timedelta(seconds=refresh_margin)
        self._report_documents = report_documents
        self._tokens: dict[RestrictedResource, AccessToken] = {}
        self._issuing: dict[RestrictedResource, threading.Lock] = {}
        # Guards the two dicts only; it is never held while a token is requested.
        self._lock = threading.Lock()

    def resource_for(self, spec: OperationSpec, *, path: str) -> RestrictedResource | None:
        """Return what the token of ``spec`` is requested for, or None when it needs none.

        Args:
            spec: The operation.
            path: The concrete path of the call; the resource of a per-document operation
                (Reports getReportDocument) names it, every other one the path template.

        Returns:
            The resource, or None for an operation that is not restricted, one whose RDT
            depends on more than its path (Reports getReportDocument) unless
            ``report_documents`` is on, or an Orders v0 operation while no personal data is
            requested.
        """
        row = self._row(spec)
        return None if row is None else self._resource(row, spec, path=path)

    def _resource(self, row: RestrictedOperation, spec: OperationSpec, *, path: str) -> RestrictedResource:
        elements = self._elements if row.takes_data_elements else ()
        return RestrictedResource(method=spec.method, path=path if row.per_document else spec.path, data_elements=elements)

    def _row(self, spec: OperationSpec) -> RestrictedOperation | None:
        """Return the restricted-operation row of ``spec`` when its calls go with an RDT, else None."""
        row = restricted_operation(spec.api, spec.operation_id)
        if row is None or not (row.automatic or self._report_documents):
            return None
        if row.takes_data_elements and not self._elements:
            return None
        return row

    def token_for(self, spec: OperationSpec, *, path: str) -> AccessToken | None:
        """Return the RDT for ``spec``, requesting one when none is held or it is near expiry.

        Args:
            spec: The operation.
            path: The concrete path of the call.

        Returns:
            The token, or None when the call goes with the LWA access token: an operation that
            needs none, or a document the Tokens API issues no token for (logged as a WARNING).

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Requesting a new token failed.
        """
        row = self._row(spec)
        if row is None:
            return None
        resource = self._resource(row, spec, path=path)
        if row.per_document:
            return self._document_token(resource, operation=spec.operation_id)
        with self._lock:
            issuing = self._issuing.setdefault(resource, threading.Lock())
        with issuing:
            with self._lock:
                token = self._tokens.get(resource)
            if token is None or token.expires_at - self._margin <= self._clock.now():
                token = _sendable(self._issuer.issue(resource, operation=spec.operation_id))
                with self._lock:
                    self._tokens[resource] = token
            return token

    def _document_token(self, resource: RestrictedResource, *, operation: str) -> AccessToken | None:
        """Request the token of one document, or return None when the Tokens API issues none for it.

        Asked again on every call, never remembered as refused: the answer is per document, an
        application may be granted the role later, and the Tokens API's one request per second
        is far above getReportDocument's own rate. A call sent again after a 5xx or a dropped
        connection asks again, and logs again if refused again.
        """
        try:
            return _sendable(self._issuer.issue(resource, operation=operation))
        except ApiError as exc:
            # Only the Tokens API's own answer carries Amazon's error entries; a Login with Amazon
            # failure on the way does not, so it never matches.
            if exc.status != _HTTP_BAD_REQUEST or not is_unsupported_document(exc.errors):
                raise
        logger.warning(
            "%s of %s %s is sent with the access token, without a Restricted Data Token: %s answered HTTP 400 "
            "'Invalid or unsupported document ID found'. Amazon answers that for a report that holds no personal data; "
            "if this report holds personal data, it may come back without it. "
            "[amazon.restricted_data] report_documents = false sends %s without asking for a token.",
            operation,
            resource.method,
            resource.path,
            _TOKENS_OPERATION,
            operation,
        )
        return None

    def invalidate(self, spec: OperationSpec, *, path: str, refused: AccessToken) -> None:
        """Forget the token of ``spec`` for the call to ``path``, so its next call requests a new one.

        Only while it is still ``refused``: another caller refused with the same token may have
        requested a new one already, and dropping that would cost one more Tokens API request
        (one per second) for every late refusal.

        Args:
            spec: The operation.
            path: The concrete path of the refused call.
            refused: The token the call was refused with.
        """
        # A per-document token is never kept, so its resource is never found.
        resource = self.resource_for(spec, path=path)
        if resource is None:
            return
        with self._lock:
            held = self._tokens.get(resource)
            if held is not None and held.value == refused.value:
                del self._tokens[resource]
