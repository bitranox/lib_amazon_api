"""Restricted operations: the calls that return personal data and take a Restricted Data Token.

No model file marks an operation as restricted, so :data:`RESTRICTED_OPERATIONS` is kept by
hand from Amazon's list (docs/systemdesign/sp-api-facts.md, section 3). Each row cites the page
it was read from; a test checks every row against the generated clients.

A Restricted Data Token (RDT) is requested for a :class:`RestrictedResource`: an HTTP method, a
path and, for three Orders v0 operations, the kinds of personal data wanted. The path may keep
its placeholders (``/orders/v0/orders/{orderId}``): such a token covers every order, which is
what lets one token serve many calls. Reports getReportDocument is the exception: its token is
requested for the concrete document path (:attr:`RestrictedOperation.per_document`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final

from .operation_key import OperationKey, check_http_method

if TYPE_CHECKING:
    from collections.abc import Mapping
    from http import HTTPMethod

    from .errors import ApiErrorDetail

__all__ = [
    "RESTRICTED_OPERATIONS",
    "DataElement",
    "RestrictedOperation",
    "RestrictedResource",
    "is_unsupported_document",
    "restricted_operation",
]

_TOKENS_PAGE = "https://developer-docs.amazon/sp-api/docs/tokens-api.md (updatedAt 2026-09-09), List of restricted operations"


class DataElement(StrEnum):
    """A kind of personal data an Orders v0 RDT can unlock (the model's ``dataElements``)."""

    BUYER_INFO = "buyerInfo"
    SHIPPING_ADDRESS = "shippingAddress"
    BUYER_TAX_INFORMATION = "buyerTaxInformation"


@dataclass(frozen=True, slots=True)
class RestrictedOperation:
    """One row of Amazon's list of restricted operations.

    Attributes:
        key: The operation, without a method (the list names none).
        takes_data_elements: The RDT request must name the personal data wanted (Orders v0
            getOrders, getOrder and getOrderItems).
        automatic: The transport fetches an RDT for every call. False for Reports
            getReportDocument, which needs one only for a restricted report type, a fact the
            path does not show; ``[amazon.restricted_data] report_documents`` switches it on.
        per_document: The RDT is requested for the concrete path of each call, never for the
            path template, and is not kept; a document the Tokens API issues no token for (see
            :func:`is_unsupported_document`) is fetched with the access token. True for Reports
            getReportDocument only: Amazon's page get-authorization-to-access-restricted-report-types.md
            (updatedAt 2026-09-09) says "the specified restricted resource can contain only a
            specific path, not a generic path".
        source: The docs page the row was read from.
    """

    key: OperationKey
    takes_data_elements: bool = False
    automatic: bool = True
    per_document: bool = False
    source: str = _TOKENS_PAGE


@dataclass(frozen=True, slots=True)
class RestrictedResource:
    """What one RDT is requested for, and the key under which it is cached.

    Attributes:
        method: The HTTP method.
        path: The path, placeholders allowed.
        data_elements: The personal data wanted; empty for every operation but three.
    """

    method: HTTPMethod
    path: str
    data_elements: tuple[DataElement, ...] = ()

    def __post_init__(self) -> None:
        check_http_method(self.method, what="a restricted resource")


def _rows(
    api: str, *operations: str, takes_data_elements: bool = False, automatic: bool = True, per_document: bool = False
) -> dict[OperationKey, RestrictedOperation]:
    return {
        key: RestrictedOperation(key=key, takes_data_elements=takes_data_elements, automatic=automatic, per_document=per_document)
        for key in (OperationKey(api=api, operation_id=operation) for operation in operations)
    }


#: Amazon's list of restricted operations, keyed by (generated package, operationId). Page rows
#: with no operation in any model file (Direct Fulfillment Shipping v1 createShippingLabels,
#: Merchant Fulfillment cancelShipmentOld) have no entry. Read-only: a row added or removed at
#: run time would switch Restricted Data Tokens on or off for every caller in the process.
RESTRICTED_OPERATIONS: Final[Mapping[OperationKey, RestrictedOperation]] = MappingProxyType(
    {
        **_rows("vendor_direct_fulfillment_orders_v1", "getOrders", "getOrder"),
        **_rows("vendor_direct_fulfillment_orders_2021_12_28", "getOrders", "getOrder"),
        **_rows(
            "vendor_direct_fulfillment_shipping_v1",
            "getShippingLabel",
            "getShippingLabels",
            "getPackingSlip",
            "getPackingSlips",
            "getCustomerInvoice",
            "getCustomerInvoices",
        ),
        **_rows(
            "vendor_direct_fulfillment_shipping_2021_12_28",
            "getShippingLabel",
            "getCustomerInvoices",
            "getCustomerInvoice",
            "getPackingSlips",
            "getPackingSlip",
        ),
        **_rows("easy_ship_2022_03_23", "createScheduledPackageBulk"),
        **_rows("merchant_fulfillment_v0", "getShipment", "cancelShipment", "createShipment"),
        **_rows("orders_v0", "getOrders", "getOrder", "getOrderItems", takes_data_elements=True),
        **_rows("orders_v0", "getOrderRegulatedInfo", "getOrderAddress", "getOrderBuyerInfo", "getOrderItemsBuyerInfo"),
        **_rows("reports_2021_06_30", "getReportDocument", automatic=False, per_document=True),
        **_rows("shipment_invoicing_v0", "getShipmentDetails"),
        **_rows("shipping_v1", "getShipment"),
    }
)


def restricted_operation(key: OperationKey) -> RestrictedOperation | None:
    """Return the restricted-operation row of an operation, or None when it is not restricted.

    Args:
        key: The operation; a method it names is ignored, as Amazon's list names none.

    Returns:
        The row, or None.

    Examples:
        >>> from http import HTTPMethod
        >>> restricted_operation(OperationKey(api="orders_v0", operation_id="getOrder", method=HTTPMethod.GET)).takes_data_elements
        True
        >>> restricted_operation(OperationKey(api="orders_2026_01_01", operation_id="getOrder")) is None
        True
    """
    return RESTRICTED_OPERATIONS.get(key.without_method())


#: Amazon's error code and message for a document the Tokens API issues no token for (MEASURED
#: against production 2026-12-12: a settlement report document, a type that holds no personal
#: data; sp-api-facts.md, section 6). What it answers for a restricted report document without the
#: role is not known.
_UNSUPPORTED_DOCUMENT_CODE = "InvalidInput"
_UNSUPPORTED_DOCUMENT_MESSAGE = "invalid or unsupported document id found"
_WHITESPACE = re.compile(r"\s+")


def _normalised(message: str) -> str:
    return _WHITESPACE.sub(" ", message).strip().removesuffix(".").rstrip().casefold()


def is_unsupported_document(errors: tuple[ApiErrorDetail, ...]) -> bool:
    """Whether a Tokens API 400 says it issues no token for the document asked for.

    The code must be ``InvalidInput`` exactly, as Amazon's codes are identifiers. The message is
    compared after folding case, collapsing runs of whitespace and dropping one trailing period, so
    a change of capitalisation or spacing still matches; a message that says anything more is a
    different answer and does not match. Every entry must match, and there must be one.

    Args:
        errors: Amazon's error entries of the answer.

    Returns:
        True when the answer is Amazon's "Invalid or unsupported document ID found".

    Examples:
        >>> from lib_amazon_api.domain.errors import ApiErrorDetail
        >>> is_unsupported_document((ApiErrorDetail("InvalidInput", "Invalid or unsupported document ID found"),))
        True
        >>> is_unsupported_document((ApiErrorDetail("InvalidInput", "invalid  or unsupported document id found."),))
        True
        >>> is_unsupported_document((ApiErrorDetail("InvalidInput", "Application does not have access to one or more requested data elements"),))
        False
        >>> is_unsupported_document(())
        False
    """
    return bool(errors) and all(error.code == _UNSUPPORTED_DOCUMENT_CODE and _normalised(error.message) == _UNSUPPORTED_DOCUMENT_MESSAGE for error in errors)
