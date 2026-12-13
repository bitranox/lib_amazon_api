"""Which report type, notification type and feed type each JSON Schema file describes (hand-kept).

Nothing in the Swagger models ties a type to a schema file, so these rows are kept by hand; each
names where its value comes from (:class:`Evidence`), and a test checks every row against that
evidence in the file itself. A row whose value comes from Amazon's documentation alone is checked
the other way: the file must name no type at all, so a spec that starts naming one fails the test
until the row is moved to that evidence.

The generator writes these rows, with the module and root class of each file, into
``lib_amazon_api/schemas/_registry.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "FEED_ROWS",
    "NOTIFICATION_ROWS",
    "REPORT_ROWS",
    "Evidence",
    "FeedRow",
    "NotificationRow",
    "ReportRow",
]


class Evidence(StrEnum):
    """Where a row's type comes from."""

    #: A one-value ``enum`` on the type field (``reportSpecification.reportType``, the envelope's ``NotificationType``).
    ENUM = "enum"
    #: The ``examples`` of the type field or of the root.
    EXAMPLE = "example"
    #: The root's ``description`` names it.
    DESCRIPTION = "description"
    #: Only Amazon's documentation links the file to the type (read 2026-12-13); the file names none.
    DOCS = "docs"


@dataclass(frozen=True, slots=True)
class ReportRow:
    """One report schema file.

    Attributes:
        file: The file, relative to ``spec/schemas``.
        report_type: The report type it describes.
        audience: ``seller`` or ``vendor`` where two files describe one report type; None where
            one file serves the type.
        evidence: Where ``report_type`` comes from.
    """

    file: str
    report_type: str
    audience: str | None
    evidence: Evidence


@dataclass(frozen=True, slots=True)
class NotificationRow:
    """One notification schema file.

    Attributes:
        file: The file, relative to ``spec/schemas``.
        notification_type: The notification type a notification of this shape carries.
        payload_version: The payload version it carries, or None where the file names none.
        evidence: Where ``notification_type`` comes from.
        extra_payload_versions: Further payload versions the file also serves, where Amazon's
            documentation names a version the file does not; empty for most rows. Only a row with
            a ``payload_version`` takes them, and no (type, version) pair may select two rows.
    """

    file: str
    notification_type: str
    payload_version: str | None
    evidence: Evidence
    extra_payload_versions: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FeedRow:
    """One feed schema file.

    Attributes:
        file: The file, relative to ``spec/schemas``.
        feed_type: The feed type.
        document: ``feed`` (what is uploaded), ``message`` (one message of it) or ``processing
            report`` (what Amazon answers).
        evidence: Where ``feed_type`` comes from.
    """

    file: str
    feed_type: str
    document: str
    evidence: Evidence


_E = Evidence

REPORT_ROWS = (
    ReportRow("reports/accountHealthReport-2020-11-18.json", "GET_V2_SELLER_PERFORMANCE_REPORT", None, _E.DOCS),
    ReportRow("reports/b2bProductOpportunitiesNotYetOnAmazonReport-2020-11-19.json", "GET_B2B_PRODUCT_OPPORTUNITIES_NOT_YET_ON_AMAZON", None, _E.DOCS),
    ReportRow("reports/b2bProductOpportunitiesRecommendedForYouReport-2020-11-19.json", "GET_B2B_PRODUCT_OPPORTUNITIES_RECOMMENDED_FOR_YOU", None, _E.DOCS),
    ReportRow("reports/endUserDataReport.json", "END_USER_DATA_REPORT", None, _E.EXAMPLE),
    ReportRow("reports/marketplaceAsinPageViewMetrics.json", "MARKETPLACE_ASIN_PAGE_VIEW_METRICS", None, _E.EXAMPLE),
    ReportRow("reports/promotionReport.json", "GET_PROMOTION_PERFORMANCE_REPORT", None, _E.EXAMPLE),
    # Two files, one report type: the account (seller or vendor) decides which shape arrives.
    ReportRow("reports/sellerCouponReport.json", "GET_COUPON_PERFORMANCE_REPORT", "seller", _E.EXAMPLE),
    ReportRow("reports/vendorCouponReport.json", "GET_COUPON_PERFORMANCE_REPORT", "vendor", _E.EXAMPLE),
    ReportRow("reports/sellerSalesAndTrafficReport.json", "GET_SALES_AND_TRAFFIC_REPORT", None, _E.ENUM),
    ReportRow("reports/sellingPartnerMarketBasketAnalysisReport.json", "GET_BRAND_ANALYTICS_MARKET_BASKET_REPORT", None, _E.ENUM),
    ReportRow("reports/sellingPartnerRepeatPurchaseReport.json", "GET_BRAND_ANALYTICS_REPEAT_PURCHASE_REPORT", None, _E.ENUM),
    ReportRow("reports/sellingPartnerSearchCatalogPerformanceReport.json", "GET_BRAND_ANALYTICS_SEARCH_CATALOG_PERFORMANCE_REPORT", None, _E.ENUM),
    ReportRow("reports/sellingPartnerSearchQueryPerformanceReport.json", "GET_BRAND_ANALYTICS_SEARCH_QUERY_PERFORMANCE_REPORT", None, _E.ENUM),
    ReportRow("reports/sellingPartnerSearchTermsReport.json", "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorForecastingReport.json", "GET_VENDOR_FORECASTING_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorInventoryReport.json", "GET_VENDOR_INVENTORY_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorNetPureProductMarginReport.json", "GET_VENDOR_NET_PURE_PRODUCT_MARGIN_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorRealTimeInventoryReport.json", "GET_VENDOR_REAL_TIME_INVENTORY_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorRealTimeSalesReport.json", "GET_VENDOR_REAL_TIME_SALES_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorRealTimeTrafficReport.json", "GET_VENDOR_REAL_TIME_TRAFFIC_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorSalesReport.json", "GET_VENDOR_SALES_REPORT", None, _E.ENUM),
    ReportRow("reports/vendorTrafficReport.json", "GET_VENDOR_TRAFFIC_REPORT", None, _E.ENUM),
)

NOTIFICATION_ROWS = (
    NotificationRow("notifications/AnyOfferChangedNotification.json", "ANY_OFFER_CHANGED", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/B2bAnyOfferChangedNotification.json", "B2B_ANY_OFFER_CHANGED", None, _E.DESCRIPTION),
    NotificationRow("notifications/BrandedItemContentChangeNotification.json", "BRANDED_ITEM_CONTENT_CHANGE", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/DataKioskQueryProcessingFinishedNotification.json", "DATA_KIOSK_QUERY_PROCESSING_FINISHED", "2023-11-15", _E.EXAMPLE),
    NotificationRow("notifications/DetailPageTrafficEventNotification.json", "DETAIL_PAGE_TRAFFIC_EVENT", "2020-09-04", _E.EXAMPLE),
    NotificationRow("notifications/FBAInventoryAvailabilityChangeNotification.json", "FBA_INVENTORY_AVAILABILITY_CHANGES", "1.0", _E.ENUM),
    NotificationRow("notifications/FBAOutboundShipmentStatusNotification.json", "FBA_OUTBOUND_SHIPMENT_STATUS", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/FeePromotionNotification.json", "FEE_PROMOTION", "1.0", _E.EXAMPLE),
    # The docs page heads this type "Version 1.0"; the file's examples (and the page's own body)
    # say 2020-09-04, which is what the row takes. A notification carrying "1.0" selects the same
    # model, since the page names that version for it. Same for REPORT_PROCESSING_FINISHED.
    NotificationRow("notifications/FeedProcessingFinishedNotification.json", "FEED_PROCESSING_FINISHED", "2020-09-04", _E.EXAMPLE, ("1.0",)),
    NotificationRow("notifications/FulfillmentOrderStatusNotification.json", "FULFILLMENT_ORDER_STATUS", "2026-07-04", _E.EXAMPLE),
    NotificationRow("notifications/ItemInventoryEventChangeNotification.json", "ITEM_INVENTORY_EVENT_CHANGE", "2020-09-04", _E.EXAMPLE),
    NotificationRow("notifications/ItemProductTypeChangeNotification.json", "ITEM_PRODUCT_TYPE_CHANGE", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/ItemSalesEventChangeNotification.json", "ITEM_SALES_EVENT_CHANGE", "2020-09-04", _E.EXAMPLE),
    NotificationRow("notifications/ListingsItemIssuesChangeNotification.json", "LISTINGS_ITEM_ISSUES_CHANGE", "1.0", _E.ENUM),
    NotificationRow("notifications/ListingsItemIssuesChangeNotification_2023-12-13.json", "LISTINGS_ITEM_ISSUES_CHANGE", "2023-12-13", _E.ENUM),
    NotificationRow("notifications/ListingsItemMfnQuantityChange.json", "LISTINGS_ITEM_MFN_QUANTITY_CHANGE", "1.0", _E.ENUM),
    # The envelope enum says LISTINGS_ITEM_STATUS_CHANGED; the root example and Amazon's notification
    # type page say LISTINGS_ITEM_STATUS_CHANGE, the type a subscription names, so the enum is the wrong side.
    NotificationRow("notifications/ListingsItemStatusChangeNotification.json", "LISTINGS_ITEM_STATUS_CHANGE", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/OrderChangeNotification.json", "ORDER_CHANGE", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/PricingHealthNotification.json", "PRICING_HEALTH", "1.0", _E.EXAMPLE),
    NotificationRow("notifications/ProductTypeDefinitionsChangeNotification.json", "PRODUCT_TYPE_DEFINITIONS_CHANGE", "1.0", _E.EXAMPLE),
    # The docs page heads this type "Version 1.0" too; see FEED_PROCESSING_FINISHED.
    NotificationRow("notifications/ReportProcessingFinishedNotification.json", "REPORT_PROCESSING_FINISHED", "2020-09-04", _E.EXAMPLE, ("1.0",)),
    NotificationRow("notifications/ShipmentTrackingMilestoneChangedNotification.json", "SHIPMENT_TRACKING_MILESTONE_CHANGED", "2026-01-30", _E.EXAMPLE),
    NotificationRow("notifications/TaxInvoiceExportStatusChange.json", "TAX_INVOICE_EXPORT_STATUS_CHANGE", None, _E.ENUM),
    NotificationRow(
        "notifications/TaxInvoiceIssuanceEligibilityStatusChangeNotification.json", "TAX_INVOICE_ISSUANCE_ELIGIBILITY_STATUS_CHANGE", None, _E.ENUM
    ),
    NotificationRow("notifications/TaxInvoiceIssuanceStatusNotification.json", "TAX_INVOICE_ISSUANCE_STATUS", None, _E.ENUM),
    NotificationRow("notifications/TransactionUpdateNotification.json", "TRANSACTION_UPDATE", "1.0", _E.EXAMPLE),
)

FEED_ROWS = (
    FeedRow("feeds/listings-feed-schema-v2.json", "JSON_LISTINGS_FEED", "feed", _E.DOCS),
    FeedRow("feeds/listings-feed-message-schema-v2.json", "JSON_LISTINGS_FEED", "message", _E.DOCS),
    # The listings feed page does not say so; the file name and its header (the same includedData
    # enum as the feed's) do.
    FeedRow("feeds/listings-feed-processing-report-schema-v2.json", "JSON_LISTINGS_FEED", "processing report", _E.DOCS),
)
