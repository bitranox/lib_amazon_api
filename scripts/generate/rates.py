"""Rate and burst of each operation: the model's usage-plan table, the override table, a default.

Amazon writes the usage plan as a Markdown table inside each operation's description, in three
forms (docs/systemdesign/sp-api-facts.md, section 4):

1. ``| Rate (requests per second) | Burst |``, a separator row, one numeric row (307 operations);
   the rate may lack a leading zero (``.5``) and goes down to ``0.0056``.
2. The same table with the placeholder row ``| n | n |`` (5 operations): no rate is stated.
3. ``| Plan type | Rate (requests per second) | Burst |`` with a ``Default`` row and a
   ``Selling partner specific`` row of ``Variable`` (2 operations): the Default row applies.

The per-API rate-limit pages can be newer than the models and add application-wide limits, so
the hand-kept :data:`OVERRIDES` table wins over the model, row by row, each row citing its page.
An operation with no rate anywhere gets :data:`DEFAULT_RATE` / :data:`DEFAULT_BURST`; the
generator lists those operations in its report and never refuses them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "DEFAULT_BURST",
    "DEFAULT_RATE",
    "OVERRIDES",
    "ModelRate",
    "RateDecision",
    "RateOverride",
    "RateParse",
    "decide_rate",
    "parse_model_rate",
]

#: Rate for an operation that states none: one request every two seconds.
DEFAULT_RATE = 0.5
#: Burst for an operation that states none.
DEFAULT_BURST = 1

_NUMBER = r"([0-9]*\.?[0-9]+)"
_SEPARATOR = r"\|[-\s|:]+\|\s*\n"
_TWO_COLUMN = re.compile(r"\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|\s*\n" + _SEPARATOR + r"\|\s*" + _NUMBER + r"\s*\|\s*([0-9]+)\s*\|")
_PLACEHOLDER = re.compile(r"\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|\s*\n" + _SEPARATOR + r"\|\s*n\s*\|\s*n\s*\|")
_PLAN_TABLE = re.compile(r"\|\s*Plan type\s*\|\s*Rate \(requests per second\)\s*\|\s*Burst\s*\|")
_PLAN_DEFAULT_ROW = re.compile(r"\|\s*Default\s*\|\s*" + _NUMBER + r"\s*\|\s*([0-9]+)\s*\|")
_ANY_RATE_HEADING = re.compile(r"Rate \(requests per second\)")


class RateParse(StrEnum):
    """What the description says about the rate."""

    NUMERIC = "numeric"
    PLACEHOLDER = "placeholder"
    NONE = "none"


@dataclass(frozen=True, slots=True)
class ModelRate:
    """The usage plan parsed from one description.

    Attributes:
        kind: Which form was found.
        rate: Requests per second when ``kind`` is NUMERIC.
        burst: Burst when ``kind`` is NUMERIC.
    """

    kind: RateParse
    rate: float | None = None
    burst: int | None = None


@dataclass(frozen=True, slots=True)
class RateOverride:
    """One row of the hand-kept override table.

    Attributes:
        source: The docs page the row was read from, with its updatedAt stamp.
        rate: Requests per second per account-application pair, or None to keep the model's.
        burst: Burst, or None to keep the model's.
        application_rate: Requests per second across the whole application, or None.
    """

    source: str
    rate: float | None = None
    burst: int | None = None
    application_rate: float | None = None


@dataclass(frozen=True, slots=True)
class RateDecision:
    """The effective usage plan the generator writes into an operation.

    Attributes:
        rate: Requests per second per account-application pair.
        burst: Burst.
        source: ``model``, ``override`` or ``default`` (the RateSource values of the runtime).
        application_rate: The application-wide rate, when known.
    """

    rate: float
    burst: int
    source: str
    application_rate: float | None = None


# The per-API rate-limit pages read for the table below (docs/systemdesign/sp-api-facts.md, section 4).
# Not in the table: the A+ Content page (aplus-api-rate-limits.md, updatedAt 2026-09-09) is a list,
# not a table - "Per-developer aggregate: 30" and per-operation numbers from 5 to 20 with no burst -
# and does not say whether a number is per account-application pair or per application, so the
# model's 10 / 10 stays. fulfillmentOutbound_2020-07-01 submitFulfillmentOrderStatusUpdate is listed
# with "-" (sandbox-only) and keeps the default. Limits a page states only for special cases
# (keyword searches, relationship updates) have no column here.
_CATALOG_ITEMS_PAGE = "https://developer-docs.amazon/sp-api/docs/catalog-items-api-rate-limits.md (updatedAt 2026-09-09)"
_CUSTOMER_FEEDBACK_PAGE = "https://developer-docs.amazon/sp-api/docs/customer-feedback-api-rate-limits.md (updatedAt 2026-09-09)"
_EXTERNAL_FULFILLMENT_PAGE = "https://developer-docs.amazon/sp-api/docs/external-fulfillment-apis-rate-limits.md (updatedAt 2026-09-09)"
_FULFILLMENT_INBOUND_PAGE = "https://developer-docs.amazon/sp-api/docs/fulfillment-inbound-api-rate-limits.md (updatedAt 2026-09-09)"
_FULFILLMENT_OUTBOUND_PAGE = "https://developer-docs.amazon/sp-api/docs/fulfillment-outbound-api-rate-limits.md (updatedAt 2026-09-30)"
_LISTINGS_ITEMS_PAGE = "https://developer-docs.amazon/sp-api/docs/listings-items-api-rate-limits.md (updatedAt 2026-09-09)"
_LISTINGS_RESTRICTIONS_PAGE = "https://developer-docs.amazon/sp-api/docs/listings-restrictions-api-rate-limits.md (updatedAt 2026-09-30)"
_PRODUCT_TYPE_DEFINITIONS_PAGE = "https://developer-docs.amazon/sp-api/docs/product-type-definitions-api-rate-limits.md (updatedAt 2026-09-09)"
_SELLER_WALLET_PAGE = "https://developer-docs.amazon/sp-api/docs/seller-wallet-api-rate-limits.md (updatedAt 2026-09-09)"
_SUPPLY_SOURCES_PAGE = "https://developer-docs.amazon/sp-api/docs/supply-sources-api-rate-limits.md (updatedAt 2026-09-09)"
_VEHICLES_PAGE = "https://developer-docs.amazon/sp-api/docs/vehicles-api-rate-limits.md (updatedAt 2026-09-09)"

#: Rows keyed by (model file name, operationId); a row wins over the model's table. 68 rows: 13
#: where the page's rate or burst differs from the model ("model r/b" names the model's), 44 where
#: only the page states a rate ("model: none"), and 11 that only add the page's application-wide
#: rate (5 of the 13 carry one too, 16 in all).
OVERRIDES: dict[tuple[str, str], RateOverride] = {
    ("catalogItems_2022-04-01.json", "getCatalogItem"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=250.0),
    ("catalogItems_2022-04-01.json", "searchCatalogItems"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=500.0),
    ("catalogItems_2020-12-01.json", "getCatalogItem"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=250.0),
    ("catalogItems_2020-12-01.json", "searchCatalogItems"): RateOverride(source=_CATALOG_ITEMS_PAGE, application_rate=500.0),
    ("catalogItemsV0.json", "listCatalogCategories"): RateOverride(source=_CATALOG_ITEMS_PAGE, rate=1.0, burst=1, application_rate=1.0),  # model 1/2
    ("customerFeedback_2024-06-01.json", "getItemReviewTopics"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getItemBrowseNode"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getBrowseNodeReviewTopics"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getItemReviewTrends"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getBrowseNodeReviewTrends"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getBrowseNodeReturnTopics"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("customerFeedback_2024-06-01.json", "getBrowseNodeReturnTrends"): RateOverride(source=_CUSTOMER_FEEDBACK_PAGE, rate=1.0, burst=10),  # model: none
    ("externalFulfillmentInventory_2024-09-11.json", "batchInventory"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=50.0, burst=100),  # model: none
    ("externalFulfillmentReturns_2024-09-11.json", "listReturns"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=10.0, burst=20),  # model: none
    ("externalFulfillmentReturns_2024-09-11.json", "getReturn"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=10.0, burst=20),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "getShipments"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=2.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "getShipment"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=2.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "processShipment"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "createPackages"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "updatePackage"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "updatePackageStatus"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "retrieveShippingOptions"): RateOverride(
        source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5
    ),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "generateInvoice"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "retrieveInvoice"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("externalFulfillmentShipments_2024-09-11.json", "generateShipLabels"): RateOverride(source=_EXTERNAL_FULFILLMENT_PAGE, rate=1.0, burst=5),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "getShipment"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=6),  # model 2/6
    ("fulfillmentInbound_2024-03-20.json", "listShipmentBoxes"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=30),  # model 2/30
    ("fulfillmentInbound_2024-03-20.json", "listDeliveryWindowOptions"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=30),  # model 2/30
    ("fulfillmentInbound_2024-03-20.json", "cancelSelfShipAppointment"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=30),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "getSelfShipAppointmentSlots"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=6),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "generateSelfShipAppointmentSlots"): RateOverride(
        source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=2
    ),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "scheduleSelfShipAppointment"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=2),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "listTransportationOptions"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=6),  # model 2/6
    ("fulfillmentInbound_2024-03-20.json", "updateItemComplianceDetails"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=2),  # model 2/6
    ("fulfillmentInbound_2024-03-20.json", "listPrepDetails"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=2.0, burst=30),  # model: none
    ("fulfillmentInbound_2024-03-20.json", "getInboundOperationStatus"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=6),  # model 2/6
    ("fulfillmentInboundV0.json", "getLabels"): RateOverride(source=_FULFILLMENT_INBOUND_PAGE, rate=5.0, burst=30),  # model 2/30
    ("fulfillmentOutbound_2020-07-01.json", "deliveryOffers"): RateOverride(source=_FULFILLMENT_OUTBOUND_PAGE, rate=10.0, burst=30),  # model 5/30
    ("listingsItems_2021-08-01.json", "deleteListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=100.0),
    ("listingsItems_2021-08-01.json", "getListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, rate=5.0, burst=5, application_rate=100.0),  # model 5/10
    ("listingsItems_2021-08-01.json", "patchListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=500.0),
    ("listingsItems_2021-08-01.json", "putListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, rate=5.0, burst=5, application_rate=100.0),  # model 5/10
    ("listingsItems_2021-08-01.json", "searchListingsItems"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=100.0),
    ("listingsItems_2020-09-01.json", "deleteListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=100.0),
    ("listingsItems_2020-09-01.json", "patchListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=500.0),
    ("listingsItems_2020-09-01.json", "putListingsItem"): RateOverride(source=_LISTINGS_ITEMS_PAGE, application_rate=100.0),
    ("listingsRestrictions_2021-08-01.json", "getListingsRestrictions"): RateOverride(source=_LISTINGS_RESTRICTIONS_PAGE, application_rate=20.0),
    ("definitionsProductTypes_2020-09-01.json", "getDefinitionsProductType"): RateOverride(
        source=_PRODUCT_TYPE_DEFINITIONS_PAGE, rate=5.0, burst=5, application_rate=100.0
    ),  # model 5/10
    ("definitionsProductTypes_2020-09-01.json", "searchDefinitionsProductTypes"): RateOverride(
        source=_PRODUCT_TYPE_DEFINITIONS_PAGE, rate=5.0, burst=5, application_rate=100.0
    ),  # model 5/10
    ("sellerWallet_2024-03-01.json", "listAccounts"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=15),  # model: none
    ("sellerWallet_2024-03-01.json", "getAccount"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=15),  # model: none
    ("sellerWallet_2024-03-01.json", "listAccountBalances"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=15),  # model: none
    ("sellerWallet_2024-03-01.json", "getTransferPreview"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "listAccountTransactions"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=15),  # model: none
    ("sellerWallet_2024-03-01.json", "createTransaction"): RateOverride(source=_SELLER_WALLET_PAGE, rate=1.0, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "getTransaction"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "listTransferSchedules"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "createTransferSchedule"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "updateTransferSchedule"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "getTransferSchedule"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("sellerWallet_2024-03-01.json", "deleteScheduleTransaction"): RateOverride(source=_SELLER_WALLET_PAGE, rate=0.5, burst=10),  # model: none
    ("supplySources_2020-07-01.json", "getSupplySources"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=10.0, burst=10),  # model: none
    ("supplySources_2020-07-01.json", "createSupplySource"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=2.0, burst=2),  # model: none
    ("supplySources_2020-07-01.json", "getSupplySource"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=40.0, burst=40),  # model: none
    ("supplySources_2020-07-01.json", "updateSupplySource"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=1.0, burst=1),  # model: none
    ("supplySources_2020-07-01.json", "archiveSupplySource"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=20.0, burst=20),  # model: none
    ("supplySources_2020-07-01.json", "updateSupplySourceStatus"): RateOverride(source=_SUPPLY_SOURCES_PAGE, rate=20.0, burst=20),  # model: none
    ("vehicles_2024-11-01.json", "getVehicles"): RateOverride(source=_VEHICLES_PAGE, rate=20.0, burst=5),  # model: none
}


def parse_model_rate(description: str) -> ModelRate:
    """Parse the usage-plan table out of an operation description.

    Args:
        description: The operation's ``description``.

    Returns:
        The parsed plan; ``kind`` NONE when no table is present.

    Raises:
        ValueError: A rate table is present but in none of the three known forms.

    Examples:
        >>> parse_model_rate("**Usage Plan:**\\n\\n| Rate (requests per second) | Burst |\\n| ---- | ---- |\\n| .5 | 10 |\\n")
        ModelRate(kind=<RateParse.NUMERIC: 'numeric'>, rate=0.5, burst=10)
        >>> parse_model_rate("no plan").kind
        <RateParse.NONE: 'none'>
    """
    numeric = _TWO_COLUMN.search(description)
    if numeric:
        return ModelRate(kind=RateParse.NUMERIC, rate=float(numeric.group(1)), burst=int(numeric.group(2)))
    if _PLACEHOLDER.search(description):
        return ModelRate(kind=RateParse.PLACEHOLDER)
    if _PLAN_TABLE.search(description):
        default_row = _PLAN_DEFAULT_ROW.search(description)
        if default_row:
            return ModelRate(kind=RateParse.NUMERIC, rate=float(default_row.group(1)), burst=int(default_row.group(2)))
    if _ANY_RATE_HEADING.search(description):
        raise ValueError("the description has a rate table in none of the known forms")
    return ModelRate(kind=RateParse.NONE)


def decide_rate(model: ModelRate, override: RateOverride | None) -> RateDecision:
    """Combine the model's plan with an override row and the default.

    Args:
        model: What the description states.
        override: The override row for the operation, or None.

    Returns:
        The effective plan; ``source`` is ``override`` when the row changed rate or burst.

    Examples:
        >>> decide_rate(ModelRate(kind=RateParse.NONE), None)
        RateDecision(rate=0.5, burst=1, source='default', application_rate=None)
        >>> decide_rate(ModelRate(kind=RateParse.NUMERIC, rate=2.0, burst=2), RateOverride(source="p", application_rate=500.0))
        RateDecision(rate=2.0, burst=2, source='model', application_rate=500.0)
    """
    rate, burst, source = model.rate, model.burst, "model"
    if rate is None or burst is None:
        rate, burst, source = DEFAULT_RATE, DEFAULT_BURST, "default"
    if override is None:
        return RateDecision(rate=rate, burst=burst, source=source)
    if override.rate is not None or override.burst is not None:
        rate = override.rate if override.rate is not None else rate
        burst = override.burst if override.burst is not None else burst
        source = "override"
    return RateDecision(rate=rate, burst=burst, source=source, application_rate=override.application_rate)
