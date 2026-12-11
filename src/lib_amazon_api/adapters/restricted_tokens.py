"""Restricted Data Tokens: requested when a restricted operation is called, kept until near expiry.

:class:`RestrictedDataTokenProvider` implements
:class:`~lib_amazon_api.application.ports.RestrictedTokenSource`. For an operation in
:data:`~lib_amazon_api.domain.restricted.RESTRICTED_OPERATIONS` it requests one token for the
operation's method and path TEMPLATE (``/orders/v0/orders/{orderId}``), so a single token serves
every order, shipment or purchase order of that operation; the Tokens API allows one request per
second, which per-order tokens would exhaust at once. Each token is kept per resource until the
refresh margin before its expiry.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import TYPE_CHECKING

from ..domain.restricted import DataElement, RestrictedResource, restricted_operation

if TYPE_CHECKING:
    from collections.abc import Iterable

    from ..application.operations import OperationSpec
    from ..application.ports import Clock, RestrictedTokenIssuer
    from ..domain.credentials import AccessToken

__all__ = ["RestrictedDataTokenProvider"]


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
        data_elements: Iterable[DataElement] = (DataElement.BUYER_INFO, DataElement.SHIPPING_ADDRESS),
        refresh_margin: float = 60.0,
        report_documents: bool = False,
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

    def resource_for(self, spec: OperationSpec) -> RestrictedResource | None:
        """Return what the token of ``spec`` is requested for, or None when it needs none.

        Args:
            spec: The operation.

        Returns:
            The resource, or None for an operation that is not restricted, one whose RDT
            depends on more than its path (Reports getReportDocument) unless
            ``report_documents`` is on, or an Orders v0 operation while no personal data is
            requested.
        """
        row = restricted_operation(spec.api, spec.operation_id)
        if row is None or not (row.automatic or self._report_documents):
            return None
        if row.takes_data_elements and not self._elements:
            return None
        elements = self._elements if row.takes_data_elements else ()
        return RestrictedResource(method=spec.method, path=spec.path, data_elements=elements)

    def token_for(self, spec: OperationSpec) -> AccessToken | None:
        """Return the RDT for ``spec``, requesting one when none is held or it is near expiry.

        Args:
            spec: The operation.

        Returns:
            The token, or None when the call goes with the LWA access token.

        Raises:
            lib_amazon_api.domain.errors.AmazonApiError: Requesting a new token failed.
        """
        resource = self.resource_for(spec)
        if resource is None:
            return None
        with self._lock:
            issuing = self._issuing.setdefault(resource, threading.Lock())
        with issuing:
            with self._lock:
                token = self._tokens.get(resource)
            if token is None or token.expires_at - self._margin <= self._clock.now():
                token = self._issuer.issue(resource)
                with self._lock:
                    self._tokens[resource] = token
            return token

    def invalidate(self, spec: OperationSpec) -> None:
        """Forget the token of ``spec``, so its next call requests a new one."""
        resource = self.resource_for(spec)
        if resource is None:
            return
        with self._lock:
            self._tokens.pop(resource, None)
