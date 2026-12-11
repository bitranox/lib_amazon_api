"""Restricted operations: the calls that return personal data and take a Restricted Data Token.

No model file marks an operation as restricted, so :data:`RESTRICTED_OPERATIONS` is kept by
hand from Amazon's list (docs/systemdesign/sp-api-facts.md, section 3). Each row cites the page
it was read from; a test checks every row against the generated clients.

A Restricted Data Token (RDT) is requested for a :class:`RestrictedResource`: an HTTP method, a
path and, for three Orders v0 operations, the kinds of personal data wanted. The path may keep
its placeholders (``/orders/v0/orders/{orderId}``): such a token covers every order, which is
what lets one token serve many calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import TYPE_CHECKING, Final, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = [
    "RESTRICTED_OPERATIONS",
    "DataElement",
    "OperationKey",
    "RestrictedOperation",
    "RestrictedResource",
    "restricted_operation",
]

_TOKENS_PAGE = "https://developer-docs.amazon/sp-api/docs/tokens-api.md (updatedAt 2026-09-09), List of restricted operations"


class DataElement(StrEnum):
    """A kind of personal data an Orders v0 RDT can unlock (the model's ``dataElements``)."""

    BUYER_INFO = "buyerInfo"
    SHIPPING_ADDRESS = "shippingAddress"
    BUYER_TAX_INFORMATION = "buyerTaxInformation"


class OperationKey(NamedTuple):
    """Names one generated operation: its package and Amazon's operation id.

    Attributes:
        api: The generated package name, for example ``orders_v0``.
        operation_id: Amazon's operation id.
    """

    api: str
    operation_id: str


@dataclass(frozen=True, slots=True)
class RestrictedOperation:
    """One row of Amazon's list of restricted operations.

    Attributes:
        api: The generated package name, for example ``orders_v0``.
        operation_id: Amazon's operation id.
        takes_data_elements: The RDT request must name the personal data wanted (Orders v0
            getOrders, getOrder and getOrderItems).
        automatic: The transport fetches an RDT for every call. False for Reports
            getReportDocument, which needs one only for a restricted report type, a fact the
            path does not show; ``[amazon.restricted_data] report_documents`` switches it on.
        source: The docs page the row was read from.
    """

    api: str
    operation_id: str
    takes_data_elements: bool = False
    automatic: bool = True
    source: str = _TOKENS_PAGE


@dataclass(frozen=True, slots=True)
class RestrictedResource:
    """What one RDT is requested for, and the key under which it is cached.

    Attributes:
        method: The HTTP method in upper case.
        path: The path, placeholders allowed.
        data_elements: The personal data wanted; empty for every operation but three.
    """

    method: str
    path: str
    data_elements: tuple[DataElement, ...] = ()


def _rows(api: str, *operations: str, takes_data_elements: bool = False, automatic: bool = True) -> dict[OperationKey, RestrictedOperation]:
    return {
        OperationKey(api, operation): RestrictedOperation(api=api, operation_id=operation, takes_data_elements=takes_data_elements, automatic=automatic)
        for operation in operations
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
        **_rows("reports_2021_06_30", "getReportDocument", automatic=False),
        **_rows("shipment_invoicing_v0", "getShipmentDetails"),
        **_rows("shipping_v1", "getShipment"),
    }
)


def restricted_operation(api: str, operation_id: str) -> RestrictedOperation | None:
    """Return the restricted-operation row of an operation, or None when it is not restricted.

    Args:
        api: The generated package name.
        operation_id: Amazon's operation id.

    Returns:
        The row, or None.

    Examples:
        >>> restricted_operation("orders_v0", "getOrder").takes_data_elements
        True
        >>> restricted_operation("orders_2026_01_01", "getOrder") is None
        True
    """
    return RESTRICTED_OPERATIONS.get(OperationKey(api, operation_id))
